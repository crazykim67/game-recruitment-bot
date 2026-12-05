import asyncio

import pytest

from recruitment.domain import DomainError
from recruitment.service import DeliveryBlocked, DeliveryRetry, Service
from recruitment.store import Store

NOW = 1796356800


class FakeDiscord:
    """Only the external Discord transport is replaced; service and SQLite are real."""
    ready = True

    def __init__(self):
        self.voices = {}
        self.cards = {}
        self.dms = []
        self.fail_dm = {}
        self.fail_card_delete = False
        self.fail_refresh = False
        self.fail_create_card = False
        self.moves = []
        self.dm_messages = {}
        self.fail_dm_delete = False
        self.fail_card_check = False

    async def ensure_voice(self, p, *, before_create=None):
        existing = next((k for k, v in self.voices.items() if v["party"] == p.id), None)
        if not existing and before_create is not None:
            await before_create()
        key = existing or 100 + len(self.voices)
        self.voices.setdefault(key, {"party": p.id, "members": []})
        return key

    async def rename_voice(self, p):
        return

    async def ensure_card(self, p):
        if self.fail_create_card:
            raise OSError("temporary network error")
        key = p.message_id or 200 + len(self.cards)
        self.cards[key] = p.to_dict()
        return key

    async def refresh_card(self, p):
        if self.fail_refresh:
            raise OSError("temporary network error")
        self.cards[p.message_id] = p.to_dict()

    def voice_members(self, p):
        if not self.ready:
            return None
        return self.voices.get(p.voice_id, {}).get("members", [])

    async def voice_exists(self, p):
        return p.voice_id in self.voices

    async def delete_voice(self, p):
        for key in list(self.voices):
            if key == p.voice_id or self.voices[key]["party"] == p.id:
                del self.voices[key]

    async def delete_card(self, p):
        if self.fail_card_delete:
            raise OSError("temporary network error")
        self.cards.pop(p.message_id, None)

    async def card_exists(self, p):
        if self.fail_card_check:
            raise OSError("temporary card check failure")
        return p.message_id in self.cards

    async def send_dm(self, p, user_id, stage):
        if failure := self.fail_dm.get(user_id):
            raise failure
        self.dms.append((p.id, user_id, stage))
        message_id = 500 + len(self.dms)
        channel_id = 200000 + user_id
        self.dm_messages[message_id] = (channel_id, p.id, user_id, stage)
        return channel_id, message_id

    async def delete_dm(self, channel_id, message_id):
        if self.fail_dm_delete:
            raise OSError("temporary DM delete error")
        if message_id in self.dm_messages:
            assert self.dm_messages[message_id][0] == channel_id
            del self.dm_messages[message_id]

    async def move_member(self, p, user_id):
        self.moves.append(user_id)
        return False


@pytest.fixture
def context(tmp_path):
    store = Store(tmp_path / "state.sqlite3")
    api = FakeDiscord()
    checkpoints = []

    async def checkpoint():
        checkpoints.append(1)

    return Service(store, api, checkpoint, guild_id=1), store, api, checkpoints


async def create(service, start=NOW + 3600):
    # Existing lifecycle cases also protect already-created v1 rooms on upgrade.
    # New scheduled-creation tests call service.create directly below.
    p = await service.create(owner_id=10, game="배그", notes="일반", capacity=2,
                             start_at=start, text_id=50, category_id=60, now=NOW)
    if not p.voice_id:
        p.voice_id = await service.api.ensure_voice(p)
        await service.persist(p)
    return p


async def test_creation_adds_owner_and_restores_without_duplicate_resources(context):
    service, store, api, checkpoints = context
    p = await create(service)
    assert store.get(p.id).status == "open"
    assert p.participants == [10]
    await service.tick(NOW + 1)
    assert len(api.voices) == len(api.cards) == 1
    assert len(checkpoints) >= 3


async def test_concurrent_joins_do_not_overfill(context):
    service, store, api, _ = context
    p = await create(service)
    await asyncio.gather(service.membership(p.id, 20, "join", NOW),
                         service.membership(p.id, 30, "join", NOW))
    p = store.get(p.id)
    assert len(p.participants) == 2
    assert len(p.waiting) == 1
    assert set(p.participants + p.waiting) == {10, 20, 30}


async def test_two_reminders_only_current_confirmed_participants_and_no_duplicates(context):
    service, store, api, _ = context
    p = await create(service)
    await service.membership(p.id, 20, "join", NOW)
    await service.membership(p.id, 30, "join", NOW)
    await service.tick(NOW + 1799)
    assert api.dms == []
    await service.tick(NOW + 1800)
    await service.tick(NOW + 1801)
    assert sorted((u, stage) for _, u, stage in api.dms) == [(10, "before"), (20, "before")]
    await service.membership(p.id, 20, "leave", NOW + 2000)
    await service.tick(NOW + 3600)
    assert [(u, stage) for _, u, stage in api.dms if stage == "start"] == [(10, "start"), (30, "start")]


async def test_restart_does_not_resend_claimed_reminder(context):
    service, store, api, checkpoint = context
    p = await create(service)
    store.claim_delivery(p.id, "before", 10, NOW + 1800)
    restarted = Service(Store(store.path), api, service.checkpoint, guild_id=1)
    await restarted.tick(NOW + 1801)
    assert api.dms == []


async def test_less_than_30_minutes_only_sends_start(context):
    service, store, api, _ = context
    await create(service, NOW + 600)
    await service.tick(NOW + 1)
    await service.tick(NOW + 600)
    assert [(u, s) for _, u, s in api.dms] == [(10, "start")]


async def test_late_join_does_not_get_past_30_minute_notice(context):
    service, store, api, _ = context
    p = await create(service)
    await service.membership(p.id, 20, "join", NOW + 1801)
    await service.tick(NOW + 1802)
    assert [(u, s) for _, u, s in api.dms] == [(10, "before")]


async def test_overdue_notices_expire_after_5_minutes(context):
    service, store, api, _ = context
    await create(service)
    await service.tick(NOW + 4000)
    assert api.dms == []


async def test_initial_empty_room_is_kept_then_last_departure_deletes_both(context):
    service, store, api, _ = context
    p = await create(service)
    await service.tick(NOW + 100)
    assert p.voice_id in api.voices
    api.voices[p.voice_id]["members"] = [10]
    await service.voice_changed(p.voice_id, NOW + 101)
    api.voices[p.voice_id]["members"] = []
    await service.voice_changed(p.voice_id, NOW + 102)
    await service.tick(NOW + 111)
    assert p.voice_id in api.voices
    await service.tick(NOW + 112)
    assert api.voices == api.cards == {}
    assert store.get(p.id).status == "closed"
    await service.tick(NOW + 3600)
    assert api.dms == []


async def test_rejoin_cancels_empty_countdown(context):
    service, store, api, _ = context
    p = await create(service)
    api.voices[p.voice_id]["members"] = [10]
    await service.voice_changed(p.voice_id, NOW + 1)
    api.voices[p.voice_id]["members"] = []
    await service.voice_changed(p.voice_id, NOW + 2)
    api.voices[p.voice_id]["members"] = [999]  # outsiders count too
    await service.tick(NOW + 20)
    assert p.voice_id in api.voices
    assert store.get(p.id).empty_since is None


async def test_disconnect_or_old_countdown_does_not_delete_before_fresh_check(context):
    service, store, api, _ = context
    p = await create(service)
    p.used, p.empty_since = True, NOW - 100
    store.save(p)
    api.ready = False
    await service.tick(NOW)
    assert p.voice_id in api.voices
    api.ready = True
    await service.resynchronize(NOW + 1)
    await service.tick(NOW + 2)
    assert p.voice_id in api.voices
    await service.tick(NOW + 11)
    assert p.voice_id not in api.voices


async def test_partial_delete_is_retried_without_notifications(context):
    service, store, api, _ = context
    p = await create(service)
    api.fail_card_delete = True
    await service.close(p.id, 10)
    assert store.get(p.id).status == "closing"
    assert api.voices == {}
    api.fail_card_delete = False
    await service.tick(NOW + 3600)
    assert store.get(p.id).status == "closed"
    assert api.cards == {}
    assert api.dms == []


async def test_edit_reschedules_only_unsent_notices_and_is_owner_only(context):
    service, store, api, _ = context
    p = await create(service)
    await service.tick(NOW + 1800)
    with pytest.raises(DomainError):
        await service.update(p.id, 20, "수정", 2, NOW + 7200, NOW + 2000)
    await service.update(p.id, 10, "수정", 2, NOW + 7200, NOW + 2000)
    await service.tick(NOW + 3600)
    await service.tick(NOW + 5400)
    assert len(api.dms) == 1
    await service.tick(NOW + 7200)
    assert [s for _, _, s in api.dms] == ["before", "start"]


async def test_blocked_dm_is_not_retried_but_known_rate_limit_is(context):
    service, store, api, _ = context
    p = await create(service)
    await service.membership(p.id, 20, "join", NOW)
    api.fail_dm = {10: DeliveryBlocked(), 20: DeliveryRetry()}
    await service.tick(NOW + 1800)
    assert store.delivery_status(p.id, "before", 10) == "blocked"
    assert store.delivery_status(p.id, "before", 20) == "retry"
    api.fail_dm = {}
    await service.tick(NOW + 1831)
    assert [(u, s) for _, u, s in api.dms] == [(20, "before")]


async def test_creation_recovers_after_card_failure(context):
    service, store, api, _ = context
    api.fail_create_card = True
    with pytest.raises(OSError):
        await create(service, NOW + 600)
    assert len(api.voices) == 1
    api.fail_create_card = False
    await service.tick(NOW + 5)
    assert len(api.voices) == len(api.cards) == 1
    assert store.active()[0].status == "open"


async def test_failed_checkpoint_does_not_create_untracked_resources(context):
    service, store, api, _ = context

    async def fail():
        raise OSError("state push failed")

    service.checkpoint = fail
    with pytest.raises(OSError):
        await create(service)
    assert api.voices == api.cards == {}


async def test_manual_voice_deletion_closes_card(context):
    service, store, api, _ = context
    p = await create(service)
    del api.voices[p.voice_id]
    await service.tick(NOW + 5)
    assert store.get(p.id).status == "closed"
    assert api.cards == {}


async def test_card_refresh_failure_does_not_lose_membership(context):
    service, store, api, _ = context
    p = await create(service)
    api.fail_refresh = True
    await service.membership(p.id, 20, "join", NOW)
    assert store.get(p.id).participants == [10, 20]
    assert store.get(p.id).card_dirty
    api.fail_refresh = False
    await service.tick(NOW + 2)
    assert api.cards[p.message_id]["participants"] == [10, 20]
    assert store.get(p.id).card_dirty is False


async def test_recovered_auto_close_does_not_delete_now_occupied_room(context):
    service, store, api, _ = context
    p = await create(service)
    p.status, p.close_reason = "closing", "empty"
    store.save(p)
    api.voices[p.voice_id]["members"] = [999]
    await service.tick(NOW + 20)
    assert p.voice_id in api.voices
    assert store.get(p.id).status == "open"


async def test_dm_checkpoint_failure_never_sends_unclaimed_notice(context):
    service, store, api, _ = context
    p = await create(service)

    async def fail():
        raise OSError("remote checkpoint failed")

    service.checkpoint = fail
    await service.tick(NOW + 1800)
    assert api.dms == []
    assert store.delivery_status(p.id, "before", 10) == "retry"


async def test_ambiguous_send_failure_is_not_retried(context):
    service, store, api, _ = context
    p = await create(service)
    api.fail_dm[10] = TimeoutError()
    await service.tick(NOW + 1800)
    assert store.delivery_status(p.id, "before", 10) == "uncertain"
    api.fail_dm = {}
    await service.tick(NOW + 1801)
    assert api.dms == []


async def test_repeated_recovery_with_failed_checkpoint_creates_no_orphans(context):
    service, store, api, _ = context

    async def fail():
        raise OSError("state still unavailable")

    service.checkpoint = fail
    with pytest.raises(OSError):
        await create(service)
    await service.tick(NOW + 5)
    await service.tick(NOW + 10)
    assert api.voices == api.cards == {}


async def test_cancel_waiting_while_first_dm_sends_prevents_later_recipient(context):
    service, store, api, _ = context
    p = await create(service)
    await service.membership(p.id, 20, "join", NOW)
    first_started, release = asyncio.Event(), asyncio.Event()
    original = api.send_dm

    async def delayed(p, user_id, stage):
        if user_id == 10:
            first_started.set()
            await release.wait()
        await original(p, user_id, stage)

    api.send_dm = delayed
    tick = asyncio.create_task(service.tick(NOW + 1800))
    await first_started.wait()
    cancel = asyncio.create_task(service.membership(p.id, 20, "leave", NOW + 1800))
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(tick, cancel)
    assert [(u, s) for _, u, s in api.dms] == [(10, "before")]


async def test_postponed_short_notice_party_gets_unsent_30_minute_reminder(context):
    service, store, api, _ = context
    p = await create(service, NOW + 600)
    await service.tick(NOW + 1)  # before stage is skipped
    await service.update(p.id, 10, "내일로 변경", 2, NOW + 86400, NOW + 100)
    await service.tick(NOW + 86400 - 1800)
    assert [(u, s) for _, u, s in api.dms] == [(10, "before")]


async def test_recovered_empty_close_gets_fresh_grace_after_reconnect(context):
    service, store, api, _ = context
    p = await create(service)
    p.used, p.status, p.close_reason, p.empty_since = True, "closing", "empty", NOW - 100
    store.save(p)
    await service.resynchronize(NOW)
    await service.tick(NOW + 1)
    assert p.voice_id in api.voices
    await service.tick(NOW + 10)
    assert p.voice_id not in api.voices


async def test_brief_voice_entry_is_not_lost_when_event_processing_waits(context):
    service, store, api, _ = context
    p = await create(service)
    # The entry is observed by the Gateway handler even if the person leaves
    # again before the delayed async handler can inspect the current cache.
    service.note_voice_entry(p.voice_id)
    await service.voice_changed(p.voice_id, NOW + 1)
    await service.tick(NOW + 11)
    assert p.voice_id not in api.voices


async def test_cancel_creation_recovers_existing_unrecorded_resources_without_creating(context):
    service, store, api, _ = context
    api.fail_create_card = True
    with pytest.raises(OSError):
        await create(service, NOW + 600)
    p = store.active()[0]
    p.voice_id = 0  # POST succeeded, but returned ID wasn't remotely checkpointed
    store.save(p)
    await service.close(p.id, 10)
    assert api.voices == api.cards == {}


async def test_failed_initial_close_checkpoint_is_retried_before_deletion(context):
    service, store, api, _ = context
    p = await create(service)

    async def fail():
        raise OSError("state unavailable")

    service.checkpoint = fail
    with pytest.raises(OSError):
        await service.close(p.id, 10)
    await service.tick(NOW + 5)
    assert p.voice_id in api.voices
    assert p.message_id in api.cards


async def test_time_spent_on_first_party_is_counted_for_later_party_expiry(context, monkeypatch):
    import time
    from types import SimpleNamespace

    import recruitment.service as service_module

    service, store, api, _ = context
    first = await create(service)
    await service.create(owner_id=20, game="롤", notes="", capacity=2, start_at=NOW + 3600,
                         text_id=50, category_id=60, now=NOW)
    clock = [0.0]
    monkeypatch.setattr(service_module, "time", SimpleNamespace(time=time.time, monotonic=lambda: clock[0]))
    original = api.send_dm

    async def delayed(p, user_id, stage):
        await original(p, user_id, stage)
        clock[0] += 301

    api.send_dm = delayed
    await service.tick(NOW + 1800)
    assert api.dms == [(first.id, 10, "before")]


async def test_repeat_join_reports_already_joined_without_writes_or_move(context):
    service, store, api, checkpoints = context
    p = await create(service)
    await service.membership(p.id, 20, "join", NOW)
    writes, moves = len(checkpoints), list(api.moves)
    with pytest.raises(DomainError, match="이미 참가하셨습니다"):
        await service.membership(p.id, 20, "join", NOW + 1)
    assert len(checkpoints) == writes and api.moves == moves
    assert store.get(p.id).participants == [10, 20]


async def test_repeat_wait_or_full_join_reports_already_waiting(context):
    service, store, api, checkpoints = context
    p = await create(service)
    await service.membership(p.id, 20, "join", NOW)
    await service.membership(p.id, 30, "join", NOW)
    for action in ("join", "wait"):
        with pytest.raises(DomainError, match="이미 대기 중"):
            await service.membership(p.id, 30, action, NOW + 1)
    assert store.get(p.id).waiting == [30]


async def test_room_numbers_survive_restart_and_are_reserved_before_creation(context):
    service, store, api, checkpoints = context
    first = await create(service)
    restarted = Service(Store(store.path), api, service.checkpoint, guild_id=1)
    second = await create(restarted)
    assert first.room_number == 1
    assert second.room_number == 2


async def test_scheduled_room_is_created_30_minutes_before_start_then_sends_dm(context):
    service, store, api, _ = context
    p = await service.create(owner_id=10, game="배그", notes="퇴근 후 한 판", capacity=4,
                             start_at=NOW + 3600, text_id=50, category_id=60, now=NOW)
    assert p.status == "open" and p.voice_id == 0
    assert api.voices == {} and len(api.cards) == 1
    await service.tick(NOW + 1799)
    assert api.voices == {} and api.dms == []
    await service.tick(NOW + 1800)
    assert len(api.voices) == 1 and store.get(p.id).voice_id != 0
    assert [(u, stage) for _, u, stage in api.dms] == [(10, "before")]
    await service.tick(NOW + 3600)
    assert [stage for _, _, stage in api.dms] == ["before", "start"]


async def test_idle_card_refreshes_at_start_once_and_schedule_edit_reenables_countdown(context):
    service, store, api, _ = context
    p = await create(service)
    refreshed = []
    refresh = api.refresh_card

    async def track(p):
        refreshed.append(p.id)
        await refresh(p)

    api.refresh_card = track
    await service.tick(NOW + 3599)
    assert refreshed == []
    await service.tick(NOW + 3600)
    assert refreshed == [p.id] and store.get(p.id).card_time_started
    await service.tick(NOW + 3601)
    assert refreshed == [p.id]
    await service.update(p.id, 10, "later", 2, NOW + 7200, NOW + 3602)
    assert not store.get(p.id).card_time_started
    await service.tick(NOW + 7200)
    assert len(refreshed) == 3 and store.get(p.id).card_time_started


async def test_failed_start_time_card_refresh_is_retried(context):
    service, store, api, _ = context
    p = await create(service)
    api.fail_refresh = True
    await service.tick(NOW + 3600)
    assert not store.get(p.id).card_time_started
    api.fail_refresh = False
    await service.tick(NOW + 3605)
    assert store.get(p.id).card_time_started


@pytest.mark.parametrize("has_voice", [False, True])
async def test_start_time_card_refresh_is_independent_of_voice_creation_failure(context, has_voice):
    service, store, api, _ = context
    p = await service.create(owner_id=10, game="롤", notes="", capacity=4,
                             start_at=NOW + 3600, text_id=50, category_id=60, now=NOW)
    if has_voice:
        p.voice_id = await api.ensure_voice(p)
        await service.persist(p)
    refreshed = []
    refresh = api.refresh_card

    async def track(p):
        refreshed.append(p.id)
        await refresh(p)

    async def fail_voice(p, **kwargs):
        raise DomainError("voice result pending")

    api.refresh_card, api.ensure_voice = track, fail_voice
    api.voice_exists = fail_voice
    await service.tick(NOW + 3600)
    assert refreshed == [p.id]
    assert store.get(p.id).card_time_started


async def test_deleted_card_discovered_at_start_never_provisions_a_new_voice_room(context):
    from recruitment.service import CardDeleted

    service, store, api, _ = context
    p = await service.create(owner_id=10, game="롤", notes="", capacity=4,
                             start_at=NOW + 3600, text_id=50, category_id=60, now=NOW)
    calls = []

    async def deleted(p):
        raise CardDeleted()

    async def voice(p, **kwargs):
        calls.append(p.id)
        return 100

    api.refresh_card, api.ensure_voice = deleted, voice
    await service.tick(NOW + 3600)
    assert calls == []
    assert store.get(p.id).status == "closed"


async def test_shutdown_drains_accepted_named_voice_id_checkpoint(context):
    service, store, api, _ = context
    entered, release = asyncio.Event(), asyncio.Event()

    async def create_voice(p, *, before_create=None):
        assert p.voice_creation_name == "처음부터 이 이름"
        await before_create()
        assert store.get(p.id).voice_create_started > 0
        entered.set()
        await release.wait()
        return 123

    api.ensure_voice = create_voice
    task = asyncio.create_task(service.create(owner_id=10, game="롤", notes="처음부터 이 이름", capacity=4,
                                              start_at=NOW + 600, text_id=50, category_id=60, now=NOW))
    await asyncio.wait_for(entered.wait(), 1)
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert store.active()[0].voice_id == 123


async def test_short_notice_party_creates_room_immediately(context):
    service, store, api, _ = context
    p = await service.create(owner_id=10, game="롤", notes="내전", capacity=4,
                             start_at=NOW + 600, text_id=50, category_id=60, now=NOW)
    assert p.voice_id != 0 and len(api.voices) == 1


async def test_not_yet_created_room_follows_edited_schedule(context):
    service, store, api, _ = context
    p = await service.create(owner_id=10, game="롤", notes="내전", capacity=4,
                             start_at=NOW + 3600, text_id=50, category_id=60, now=NOW)
    await service.update(p.id, 10, "늦은 내전", 4, NOW + 7200, NOW + 1)
    await service.tick(NOW + 1800)
    assert api.voices == {} and api.dms == []
    await service.tick(NOW + 5400)
    assert len(api.voices) == 1 and len(api.dms) == 1


async def test_join_before_voice_creation_does_not_attempt_move(context):
    service, store, api, _ = context
    p = await service.create(owner_id=10, game="롤", notes="내전", capacity=4,
                             start_at=NOW + 3600, text_id=50, category_id=60, now=NOW)
    await service.membership(p.id, 20, "join", NOW + 1)
    assert api.moves == []
    assert store.get(p.id).participants == [10, 20]


async def test_voluntary_waiter_can_join_if_a_seat_is_available(context):
    service, store, api, _ = context
    p = await create(service)
    await service.membership(p.id, 20, "wait", NOW)
    await service.membership(p.id, 20, "join", NOW + 1)
    assert store.get(p.id).participants == [10, 20]
    assert store.get(p.id).waiting == []


async def test_close_removes_both_sent_dm_notices(context):
    service, store, api, _ = context
    p = await create(service)
    await service.tick(NOW + 1800)
    await service.tick(NOW + 3600)
    assert len(api.dm_messages) == 2
    await service.close(p.id, 10)
    assert api.dm_messages == {}
    assert store.get(p.id).status == "closed"


async def test_empty_voice_cleanup_removes_sent_dm(context):
    service, store, api, _ = context
    p = await create(service)
    await service.tick(NOW + 1800)
    api.voices[p.voice_id]["members"] = [10]
    await service.voice_changed(p.voice_id, NOW + 1801)
    api.voices[p.voice_id]["members"] = []
    await service.voice_changed(p.voice_id, NOW + 1802)
    await service.tick(NOW + 1812)
    assert store.get(p.id).status == "closed"
    assert api.dm_messages == {}


async def test_dm_cleanup_does_not_remove_another_partys_messages(context):
    service, store, api, _ = context
    first = await create(service)
    second = await create(service)
    await service.tick(NOW + 1800)
    await service.close(first.id, 10)
    assert len(api.dm_messages) == 1
    assert next(iter(api.dm_messages.values()))[1] == second.id


async def test_dm_deletion_failure_survives_restart_and_retries_after_closed(context):
    service, store, api, _ = context
    p = await create(service)
    await service.tick(NOW + 1800)
    api.fail_dm_delete = True
    await service.close(p.id, 10)
    assert store.get(p.id).status == "closed" and len(api.dm_messages) == 1
    restarted = Service(Store(store.path), api, service.checkpoint, guild_id=1)
    api.fail_dm_delete = False
    await restarted.tick(9999999999)
    assert api.dm_messages == {}


async def test_partially_deleted_party_still_cleans_dms_when_voice_is_gone(context):
    service, store, api, _ = context
    p = await create(service)
    await service.tick(NOW + 1800)
    api.fail_card_delete = True
    await service.close(p.id, 10)
    assert store.get(p.id).status == "closing"
    assert api.voices == {} and api.dm_messages == {}


async def test_former_participant_dm_is_also_removed_on_party_close(context):
    service, store, api, _ = context
    p = await create(service)
    await service.membership(p.id, 20, "join", NOW)
    await service.tick(NOW + 1800)
    await service.membership(p.id, 20, "leave", NOW + 1801)
    assert len(api.dm_messages) == 2
    await service.close(p.id, 10)
    assert api.dm_messages == {}


async def test_external_card_delete_closes_room_and_cleans_dms(context):
    service, store, api, _ = context
    p = await create(service)
    await service.tick(NOW + 1800)
    del api.cards[p.message_id]
    await service.message_deleted(p.text_id, p.message_id)
    assert store.get(p.id).status == "closed"
    assert api.dm_messages == {} and api.voices == {}


async def test_unrelated_message_delete_does_not_close_party(context):
    service, store, api, _ = context
    p = await create(service)
    await service.message_deleted(p.text_id, 99999)
    assert store.get(p.id).status == "open"


async def test_deleted_card_during_downtime_is_detected_after_resync(context):
    service, store, api, _ = context
    p = await create(service)
    await service.tick(NOW + 1800)
    del api.cards[p.message_id]
    await service.resynchronize(NOW + 1801)
    await service.tick(NOW + 1802)
    assert store.get(p.id).status == "closed"
    assert api.dm_messages == {}


async def test_cancelled_empty_room_cleanup_keeps_its_dm_notices(context):
    service, store, api, _ = context
    p = await create(service)
    await service.tick(NOW + 1800)
    api.voices[p.voice_id]["members"] = [10]
    await service.voice_changed(p.voice_id, NOW + 1801)
    api.voices[p.voice_id]["members"] = []
    await service.voice_changed(p.voice_id, NOW + 1802)
    api.voices[p.voice_id]["members"] = [10]
    await service.tick(NOW + 1815)
    assert store.get(p.id).status == "open" and len(api.dm_messages) == 1


async def test_transient_reconnect_card_check_is_retried_before_more_dm(context):
    service, store, api, _ = context
    p = await create(service)
    await service.tick(NOW + 1800)
    del api.cards[p.message_id]
    api.fail_card_check = True
    await service.resynchronize(NOW + 1801)
    api.fail_card_check = False
    await service.tick(NOW + 1802)
    assert store.get(p.id).status == "closed" and api.dm_messages == {}


@pytest.mark.parametrize("phase", ["creating", "closing"])
async def test_reconnect_does_not_reopen_deleted_cards_from_intermediate_states(context, phase):
    service, store, api, _ = context
    p = await create(service)
    await service.tick(NOW + 1800)
    p = store.get(p.id)
    p.status, p.close_reason = phase, "empty" if phase == "closing" else ""
    store.save(p)
    api.voices[p.voice_id]["members"] = [10]
    del api.cards[p.message_id]
    await service.resynchronize(NOW + 1801)
    await service.tick(NOW + 1802)
    assert store.get(p.id).status == "closed" and api.dm_messages == {}


async def test_orderly_shutdown_drains_an_accepted_dm_and_records_receipt(context):
    service, store, api, _ = context
    p = await create(service)
    accepted, release = asyncio.Event(), asyncio.Event()
    original = api.send_dm

    async def delayed_result(*args):
        receipt = await original(*args)
        accepted.set()
        await release.wait()
        return receipt

    api.send_dm = delayed_result
    task = asyncio.create_task(service.tick(NOW + 1800))
    await accepted.wait()
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(task, return_exceptions=True)
    restarted = Service(Store(store.path), api, service.checkpoint, guild_id=1)
    await restarted.close(p.id, 10)
    assert api.dm_messages == {}
