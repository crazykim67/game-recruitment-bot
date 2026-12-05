import asyncio
import logging
import time
import uuid

from .domain import DomainError, Party, edit, join, leave, recipients, reminder_time, voice_title, wait
from .store import Store

LOG = logging.getLogger(__name__)


class DeliveryBlocked(Exception):
    pass


class DeliveryRetry(Exception):
    """Known not to have been delivered, e.g. a rejected rate-limited request."""


class CardDeleted(Exception):
    """Discord confirmed a known recruitment card no longer exists."""


class Service:
    def __init__(self, store: Store, api, checkpoint, guild_id: int):
        self.store, self.api, self.checkpoint, self.guild_id = store, api, checkpoint, guild_id
        self.lock = asyncio.Lock()
        self._tick_lock = asyncio.Lock()
        self.observed_entries = set()

    async def persist(self, p=None):
        if p is not None:
            if self.observed_entries.intersection([p.voice_id, *p.extra_voice_ids]):
                p.used = True
            self.store.save(p)
        await self.checkpoint()

    def get_open(self, party_id):
        p = self.store.get(party_id)
        if not p or p.status != "open" or p.guild_id != self.guild_id:
            raise DomainError("이미 종료되었거나 아직 준비 중인 모집입니다.")
        if p.card_check_pending:
            raise DomainError("모집 글을 다시 확인하고 있어요. 잠시 후 다시 눌러 주세요.")
        return p

    async def create(self, *, owner_id, game, notes, capacity, start_at, text_id, category_id, now=None):
        now = time.time() if now is None else now
        if not game.strip() or len(game.strip()) > 80 or len(notes) > 500:
            raise DomainError("게임명은 1~80자, 특이사항은 500자 이내로 입력하세요.")
        if capacity is not None and not 1 <= capacity <= 99:
            raise DomainError("인원은 1~99명 또는 제한 없음으로 입력하세요.")
        if start_at <= now:
            raise DomainError("시작 시간은 현재보다 미래여야 합니다.")
        async with self.lock:
            if len(self.store.active()) >= 100:
                raise DomainError("진행 중인 모집이 100개입니다. 종료된 모집을 먼저 정리하세요.")
            p = Party(
                id=uuid.uuid4().hex,
                guild_id=self.guild_id,
                owner_id=owner_id,
                game=game.strip(),
                notes=notes,
                capacity=capacity,
                start_at=start_at,
                created_at=now,
                participants=[owner_id],
                joined_at={owner_id: now},
                text_id=text_id,
                category_id=category_id,
                room_number=self.store.allocate_room_number(),
            )
            await self.persist(p)  # before any Discord side effect
            await self._finish_create(p, now)
            if p.status in ("closing", "closed"):
                raise DomainError("모집 글이 삭제되어 파티를 종료했습니다.")
            return p

    async def _ensure_voice(self, p):
        await self.persist(p)
        if not self.api.ready:
            return
        if not p.voice_id:
            if not p.voice_provisioning:
                p.voice_creation_name = voice_title(p)
            p.voice_provisioning = True
            await self.persist(p)
            provision = asyncio.create_task(self._assign_voice(p))
            try:
                await asyncio.shield(provision)
            except asyncio.CancelledError:
                await provision  # Keep an accepted create's exact ID before releasing the lock.
                raise
        await self._rename_voice(p)

    async def _assign_voice(self, p):
        async def before_create(attempted=True):
            p.voice_create_started = time.time() if attempted else 0
            await self.persist(p)

        p.voice_id = await self.api.ensure_voice(p, before_create=before_create)
        p.card_dirty = True
        await self.persist(p)

    async def _finish_create(self, p, now):
        await self.persist(p)
        if not self.api.ready:
            return
        if now >= p.start_at - 1800:
            await self._ensure_voice(p)
        if not p.message_id:
            p.message_id = await self.api.ensure_card(p)
            await self.persist(p)
        p.status, p.card_dirty = "open", True
        await self.persist(p)
        await self._refresh(p, now)

    async def membership(self, party_id, user_id, action, now=None):
        now = time.time() if now is None else now
        async with self.lock:
            p = self.get_open(party_id)
            if action == "join":
                if user_id in p.participants:
                    raise DomainError("이미 참가하셨습니다.")
                if user_id in p.waiting and p.capacity is not None and len(p.participants) >= p.capacity:
                    raise DomainError("이미 대기 중입니다. 자리가 나면 순서대로 참가하게 됩니다.")
                join(p, user_id, now)
            elif action == "wait":
                if user_id in p.waiting:
                    raise DomainError("이미 대기 중입니다.")
                wait(p, user_id)
            elif action == "leave":
                leave(p, user_id, now)
            else:
                raise DomainError("알 수 없는 참가 동작입니다.")
            p.card_dirty = True
            await self.persist(p)
            await self._refresh(p, now)
            if p.status != "open":
                raise DomainError("모집 글이 삭제되어 파티를 종료했습니다.")
            moved = False
            if action == "join" and user_id in p.participants and p.voice_id:
                try:
                    moved = await self.api.move_member(p, user_id)
                except Exception as error:
                    LOG.warning("음성 이동 실패: %s", type(error).__name__)
            return p, moved

    async def update(self, party_id, editor_id, notes, capacity, start_at, now=None):
        now = time.time() if now is None else now
        async with self.lock:
            p = self.get_open(party_id)
            edit(p, editor_id, notes, capacity, start_at, now)
            p.card_dirty = True
            await self.persist(p)
            if p.voice_id:
                await self._rename_voice(p)
            await self._refresh(p, now)
            if p.status != "open":
                raise DomainError("모집 글이 삭제되어 파티를 종료했습니다.")
            return p

    async def close(self, party_id, actor_id, *, administrator=False):
        async with self.lock:
            p = self.store.get(party_id)
            if p is None and str(party_id).isdecimal() and int(party_id) > 0:
                p = next((item for item in self.store.active() if item.room_number == int(party_id)), None)
            if not p or p.guild_id != self.guild_id or p.status == "closed":
                raise DomainError("이미 종료된 모집입니다.")
            if actor_id != p.owner_id and not administrator:
                raise DomainError("모집 글은 작성자만 삭제할 수 있습니다.")
            p.status, p.close_reason = "closing", "manual"
            await self.persist(p)
            await self._finish_close(p)
        await self.cleanup_dms()
        return p

    async def message_deleted(self, channel_id, message_id):
        async with self.lock:
            p = next((item for item in self.store.active()
                      if item.guild_id == self.guild_id and item.text_id == channel_id
                      and item.message_id == message_id and (item.status in ("creating", "open")
                      or (item.status == "closing" and item.close_reason == "empty"))), None)
            if p is None:
                return
            p.status, p.close_reason = "closing", "message"
            await self.persist(p)
            await self._finish_close(p)
        await self.cleanup_dms()

    async def _finish_close(self, p):
        # A previous checkpoint may have failed after updating only local SQLite.
        await self.persist(p)
        if not self.api.ready:
            return
        if p.close_reason == "empty":
            current = self.api.voice_members(p)
            if current is None:
                return
            if current:
                p.status, p.close_reason, p.empty_since = "open", "", None
                await self.persist(p)
                return
        try:
            await self.api.delete_voice(p)
            self.store.queue_dm_cleanup(p.id)
            await self.persist()
            await self.api.delete_card(p)
        except Exception as error:
            LOG.warning("자원 정리 재시도 예정: %s", type(error).__name__)
            return
        p.status, p.empty_since = "closed", None
        await self.persist(p)

    async def cleanup_dms(self, now=None):
        now = time.time() if now is None else now
        if not self.api.ready:
            return
        for receipt in self.store.pending_dm_cleanup(now):
            async with self.lock:
                try:
                    await self.persist()  # Persist deletion intent before the API side effect.
                    try:
                        await self.api.delete_dm(receipt["channel_id"], receipt["message_id"])
                    except Exception as error:
                        self.store.defer_dm_cleanup(receipt["message_id"], now)
                        LOG.warning("알림 DM 삭제 재시도 예정: %s", type(error).__name__)
                    else:
                        self.store.finish_dm_cleanup(receipt["message_id"])
                    await self.persist()
                except Exception as error:
                    LOG.warning("알림 DM 정리 상태 저장 재시도: %s", type(error).__name__)
            await asyncio.sleep(0)

    async def _refresh(self, p, now=None):
        now = time.time() if now is None else now
        try:
            await self.api.refresh_card(p)
        except CardDeleted:
            p.status, p.close_reason, p.card_check_pending = "closing", "message", False
            await self.persist(p)
            await self._finish_close(p)
            return
        except Exception as error:
            LOG.warning("모집 카드 갱신 재시도 예정: %s", type(error).__name__)
            return
        p.card_dirty = False
        p.card_time_started = now >= p.start_at
        await self.persist(p)

    async def _rename_voice(self, p):
        try:
            before = p.voice_label
            await self.api.rename_voice(p)
            if p.voice_label != before:
                await self.persist(p)
        except Exception as error:
            LOG.warning("음성방 표시 이름 정리 재시도: %s", type(error).__name__)

    async def _observe(self, p, now, reset=False):
        members = self.api.voice_members(p)
        if members is None:
            return
        before = (p.used, p.empty_since)
        if self.observed_entries.intersection([p.voice_id, *p.extra_voice_ids]):
            p.used = True
        if members:
            p.used, p.empty_since = True, None
        elif p.used and (p.empty_since is None or reset):
            p.empty_since = now
        if before != (p.used, p.empty_since):
            await self.persist(p)

    async def voice_changed(self, channel_id, now=None):
        now = time.time() if now is None else now
        async with self.lock:
            for p in self.store.active():
                if not p.voice_id:
                    continue
                if p.status == "open" and channel_id in [p.voice_id, *p.extra_voice_ids]:
                    await self._observe(p, now)

    def note_voice_entry(self, channel_id):
        # Capture Gateway event evidence before waiting for a network-held lock.
        self.observed_entries.add(channel_id)

    async def resynchronize(self, now=None):
        now = time.time() if now is None else now
        async with self.lock:
            for p in self.store.active():
                if p.message_id and (p.status in ("creating", "open")
                                     or (p.status == "closing" and p.close_reason == "empty")):
                    if not await self._verify_card(p):
                        continue
                if p.status == "closing" and p.close_reason == "empty":
                    if await self.api.voice_exists(p):
                        p.status, p.empty_since, p.close_reason = "open", None, ""
                        await self.persist(p)
                if p.status == "open":
                    await self._observe(p, now, reset=True)

    async def _verify_card(self, p):
        try:
            present = await self.api.card_exists(p)
        except Exception as error:
            p.card_check_pending = True
            await self.persist(p)
            LOG.warning("모집 글 확인 재시도 예정: %s", type(error).__name__)
            return False
        if present is False:
            p.status, p.close_reason, p.card_check_pending = "closing", "message", False
            await self.persist(p)
            await self._finish_close(p)
            return False
        if p.card_check_pending:
            p.card_check_pending = False
            await self.persist(p)
        return True

    async def _send_claimed_dm(self, p, user_id, stage, current):
        receipt = None
        try:
            receipt = await self.api.send_dm(p, user_id, stage)
            status = "sent"
        except DeliveryBlocked:
            status = "blocked"
        except DeliveryRetry:
            status = "retry"
        except Exception as error:
            status = "uncertain"
            LOG.warning("DM 전달 결과 불확실: %s", type(error).__name__)
        self.store.finish_delivery(p.id, stage, user_id, status, current, receipt=receipt)
        await self.persist()

    async def _reminders(self, party_id, now):
        started = time.monotonic()
        for stage in ("before", "start"):
            async with self.lock:
                p = self.store.get(party_id)
                current = now + time.monotonic() - started
                if not p or p.status != "open" or not self.api.ready:
                    return
                if stage in p.completed_stages or current < reminder_time(p, stage):
                    continue
                candidate_ids = recipients(p, stage)
            for user_id in candidate_ids:
                async with self.lock:
                    # One recipient per lock acquisition. A queued cancel/edit can
                    # take effect before the next recipient's claim is committed.
                    p = self.store.get(party_id)
                    current = now + time.monotonic() - started
                    if not p or p.status != "open" or not p.voice_id or not self.api.ready:
                        return
                    due = reminder_time(p, stage)
                    if stage in p.completed_stages or current < due or current - due > 300:
                        break
                    if user_id not in recipients(p, stage):
                        continue
                    if not self.store.claim_delivery(p.id, stage, user_id, current):
                        continue
                    try:
                        await self.persist()
                    except Exception:
                        self.store.finish_delivery(p.id, stage, user_id, "retry", current)
                        raise
                    delivery = asyncio.create_task(self._send_claimed_dm(p, user_id, stage, current))
                    try:
                        await asyncio.shield(delivery)
                    except asyncio.CancelledError:
                        await delivery  # Preserve an accepted send's IDs before shutdown releases the lock.
                        raise
                await asyncio.sleep(0)
            async with self.lock:
                p = self.store.get(party_id)
                current = now + time.monotonic() - started
                if not p or p.status != "open":
                    return
                due = reminder_time(p, stage)
                if current < due:
                    continue
                statuses = [self.store.delivery_status(p.id, stage, u) for u in recipients(p, stage)]
                if current - due > 300 or all(s not in (None, "retry") for s in statuses):
                    if stage not in p.completed_stages:
                        p.completed_stages.append(stage)
                        await self.persist(p)

    async def tick(self, now=None):
        now = time.time() if now is None else now
        started = time.monotonic()
        if not self.api.ready:
            return
        async with self._tick_lock:
            for p in self.store.active():
                try:
                    async with self.lock:
                        p = await self._process_party(p.id, now + time.monotonic() - started)
                    if p is not None and p.status == "open":
                        await self._reminders(p.id, now + time.monotonic() - started)
                except Exception as error:
                    LOG.warning("모집 작업 재시도 예정: %s", type(error).__name__)
            await self.cleanup_dms(now)
            self.store.prune(now - 7 * 86400)

    async def _process_party(self, party_id, now):
        p = self.store.get(party_id)
        if not p or not self.api.ready:
            return None
        if p.card_check_pending:
            if not await self._verify_card(p):
                return None
            if p.status == "closing" and p.close_reason == "empty" and await self.api.voice_exists(p):
                p.status, p.close_reason, p.empty_since = "open", "", None
                await self.persist(p)
            if p.status == "open":
                await self._observe(p, now, reset=True)
        if p.status == "creating":
            await self._finish_create(p, now)
            return p if p.status == "open" else None
        if p.status == "closing":
            await self._finish_close(p)
            return None
        if p.status != "open":
            return None
        if not p.room_number:
            p.room_number = self.store.allocate_room_number()
            p.card_dirty = True
            await self.persist(p)
        if p.card_dirty or (now >= p.start_at and not p.card_time_started):
            await self._refresh(p, now)
            if p.status != "open":
                return None
        if not p.voice_id:
            if now >= p.start_at - 1800:
                await self._ensure_voice(p)
            if p.card_dirty:
                await self._refresh(p, now)
            return p
        if not await self.api.voice_exists(p):
            p.status = "closing"
            await self.persist(p)
            await self._finish_close(p)
            return None
        await self._rename_voice(p)
        await self._observe(p, now)
        if p.used and p.empty_since is not None and now - p.empty_since >= 10:
            # Re-read current members after checkpoint/network awaits.
            current = self.api.voice_members(p)
            if current is not None and not current:
                p.status, p.close_reason = "closing", "empty"
                await self.persist(p)
                # One final check after the remote checkpoint.
                current = self.api.voice_members(p)
                if current is None or current:
                    p.status, p.empty_since = "open", None
                    await self.persist(p)
                else:
                    await self._finish_close(p)
                return None
        if p.card_dirty or (now >= p.start_at and not p.card_time_started):
            await self._refresh(p, now)
        return p
