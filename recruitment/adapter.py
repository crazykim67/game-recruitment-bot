import logging
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import discord

from .domain import DomainError, voice_title
from .service import CardDeleted, DeliveryBlocked, DeliveryRetry
from .ui import SAFE_MENTIONS, PartyView, build_card, build_dm

LOG = logging.getLogger(__name__)


class DiscordAdapter:
    def __init__(self, bot):
        self.bot = bot
        self._logged_channel_fallback = False

    @property
    def ready(self):
        return self.bot.live_gateway() and self.bot.synchronized

    def guild(self):
        guild = self.bot.get_guild(self.bot.settings.guild_id)
        if guild is None:
            raise DomainError("대상 서버에 봇이 없거나 아직 연결 중입니다.")
        return guild

    def voice_members(self, p):
        if not self.bot.voice_snapshot_ready or not self.bot.live_gateway():
            return None
        users = set()
        for channel_id in [p.voice_id, *p.extra_voice_ids]:
            channel = self.guild().get_channel(channel_id)
            if isinstance(channel, discord.VoiceChannel):
                users.update(channel.voice_states)
        return list(users)

    def assert_fresh(self, epoch):
        if not self.ready or epoch != self.bot.gateway_epoch:
            raise DomainError("서버 연결을 다시 확인 중입니다. 잠시 후 다시 시도해 주세요.")

    def voice_name(self, p):
        return voice_title(p)

    def creation_voice_name(self, p):
        return f"파티 준비 중 · {p.id[:12]}" if p.room_number else self.legacy_voice_name(p)

    def legacy_voice_name(self, p):
        game = re.sub(r"[\r\n@#]", "", p.game).strip()[:55] or "게임"
        return f"{game}-{p.id}"

    async def rename_voice(self, p):
        epoch = self.bot.gateway_epoch
        self.assert_fresh(epoch)
        for channel_id in [p.voice_id, *p.extra_voice_ids]:
            channel = self.guild().get_channel(channel_id)
            if channel is None:
                try:
                    channel = await self.guild().fetch_channel(channel_id)
                    self.assert_fresh(epoch)
                except discord.NotFound:
                    return
            if isinstance(channel, discord.VoiceChannel):
                if channel.name in {self.legacy_voice_name(p), self.creation_voice_name(p),
                                     p.voice_creation_name, p.voice_label}:
                    if channel.name != self.voice_name(p):
                        await channel.edit(name=self.voice_name(p), reason="파티 이름 적용")
                        self.assert_fresh(epoch)
        p.voice_label = self.voice_name(p)

    def matching_voices(self, p, channels):
        ids = {p.voice_id, *p.extra_voice_ids} - {0}
        names = set()
        if not p.voice_id and not p.voice_creation_name:
            if p.voice_provisioning:
                names.add(self.creation_voice_name(p))
            if not p.room_number:  # Legacy runs attempted a room immediately.
                names.add(self.legacy_voice_name(p))
        store = getattr(self.bot, "store", None)
        owned_elsewhere = {channel_id for other in store.active() if other.id != p.id
                           for channel_id in [other.voice_id, *other.extra_voice_ids] if channel_id} if store else set()
        return [c for c in channels if isinstance(c, discord.VoiceChannel) and
                c.id not in owned_elsewhere and
                (c.id in ids or (c.category_id == p.category_id and c.name in names))]

    async def voice_exists(self, p):
        channel = self.guild().get_channel(p.voice_id)
        if channel is not None:
            return isinstance(channel, discord.VoiceChannel)
        try:
            return isinstance(await self.guild().fetch_channel(p.voice_id), discord.VoiceChannel)
        except discord.NotFound:
            return False

    async def fetch_voice_channels(self):
        guild = self.guild()
        try:
            return await guild.fetch_channels()
        except discord.InvalidData as error:
            # discord.py 2.7.1 aborts the entire REST list on an unknown channel
            # type (e.g. Server Home). Parse only voice payloads from the same
            # fresh endpoint, retaining lost-POST recovery and epoch checks.
            # This compatibility path uses the pinned library's HTTP/state API.
            payloads = await guild._state.http.get_all_guild_channels(guild.id)
            channels = [discord.VoiceChannel(state=guild._state, guild=guild, data=data)
                        for data in payloads if data["type"] == discord.ChannelType.voice.value]
            if not self._logged_channel_fallback:
                LOG.warning("채널 형식 호환 처리 적용: %s", error)
                self._logged_channel_fallback = True
            return channels

    async def recover_named_voices(self, p, channels, *, closing=False):
        # Final names are not unique ownership evidence. Only the bot's exact
        # audit reason/target can recover an accepted create with a lost result.
        after = datetime.fromtimestamp(p.voice_create_started, timezone.utc) - timedelta(seconds=5)
        ids = set()
        try:
            async for entry in self.guild().audit_logs(limit=None, after=after,
                                                       action=discord.AuditLogAction.channel_create,
                                                       user=discord.Object(id=self.bot.user.id)):
                if (entry.reason == f"게임 모집 {p.id}" and entry.user is not None
                        and entry.user.id == self.bot.user.id and entry.target is not None):
                    ids.add(entry.target.id)
        except discord.Forbidden:
            raise DomainError("음성방 생성 결과를 확인할 수 없습니다. 봇의 감사 로그 보기 권한을 허용하면 "
                              "기존 방을 확인해 복구합니다. 같은 이름의 다른 방은 건드리지 않습니다.") from None
        store = getattr(self.bot, "store", None)
        elsewhere = {channel_id for other in store.active() if other.id != p.id
                     for channel_id in [other.voice_id, *other.extra_voice_ids] if channel_id} if store else set()
        matches = [c for c in channels if isinstance(c, discord.VoiceChannel)
                   and c.id in ids and c.id not in elsewhere]
        if not matches and not (closing and ids):
            raise DomainError("이전 음성방 생성 결과를 확인 중입니다. 중복 방을 만들지 않고 다시 확인합니다.")
        return matches

    async def ensure_voice(self, p, *, before_create=None):
        epoch = self.bot.gateway_epoch
        self.assert_fresh(epoch)
        guild = self.guild()
        channels = await self.fetch_voice_channels()
        self.assert_fresh(epoch)
        matches = self.matching_voices(p, channels)
        if not matches and p.voice_creation_name and p.voice_create_started:
            matches = await self.recover_named_voices(p, channels)
            self.assert_fresh(epoch)
        if not matches:
            category = guild.get_channel(p.category_id)
            if not isinstance(category, discord.CategoryChannel):
                raise DomainError("음성방 카테고리가 없습니다. 관리자가 /모집설정을 다시 실행해야 합니다.")
            creation_name = p.voice_creation_name or self.creation_voice_name(p)
            if p.voice_creation_name and before_create is not None:
                try:
                    await before_create()
                    self.assert_fresh(epoch)
                except Exception:
                    # No HTTP create has been invoked yet. A disconnect or a
                    # failed checkpoint must not leave a fictitious POST intent.
                    p.voice_create_started = 0
                    await before_create(False)
                    raise
            created = await guild.create_voice_channel(creation_name, category=category,
                                                       reason=f"게임 모집 {p.id}")
            if p.voice_creation_name:
                return created.id
            # The HTTP client may retry an ambiguous POST. Reconcile all tagged
            # rooms without deleting one that somebody may already have entered.
            channels = await self.fetch_voice_channels()
            self.assert_fresh(epoch)
            matches = self.matching_voices(p, channels) or [created]
        matches.sort(key=lambda c: c.id)
        p.extra_voice_ids = [c.id for c in matches[1:]]
        return matches[0].id

    def text_channel(self, p):
        channel = self.guild().get_channel(p.text_id)
        if not isinstance(channel, discord.TextChannel):
            raise DomainError("모집 채널이 없습니다. 관리자가 /모집설정을 다시 실행해야 합니다.")
        return channel

    def is_our_card(self, message, p):
        if message.author.id != self.bot.user.id or not message.embeds:
            return False
        embed = message.embeds[0]
        if embed.footer.text == f"모집 ID: {p.id}":
            return True
        url = urlparse(embed.url or "")
        return url.hostname == "discord.com" and parse_qs(url.query).get("party") == [p.id]

    async def ensure_card(self, p):
        channel = self.text_channel(p)
        if p.message_id:
            try:
                message = await channel.fetch_message(p.message_id)
                if not self.is_our_card(message, p):
                    raise DomainError("저장된 메시지는 봇이 만든 모집 글이 아닙니다.")
                return message.id
            except discord.NotFound:
                raise CardDeleted() from None
        # Recover a POST whose result was lost before the checkpoint.
        after = datetime.fromtimestamp(p.created_at, timezone.utc) - timedelta(seconds=5)
        async for message in channel.history(limit=None, after=after, oldest_first=False):
            if self.is_our_card(message, p):
                return message.id
        view = PartyView(self.bot, p.id)
        if p.status != "open":
            for item in view.children:
                item.disabled = True
        message = await channel.send(embed=build_card(p), view=view, allowed_mentions=SAFE_MENTIONS)
        return message.id

    async def refresh_card(self, p):
        channel = self.text_channel(p)
        try:
            message = await channel.fetch_message(p.message_id)
            if not self.is_our_card(message, p):
                raise DomainError("수정하려는 메시지가 봇의 모집 글이 아닙니다.")
        except discord.NotFound:
            raise CardDeleted() from None
        await message.edit(embed=build_card(p), view=PartyView(self.bot, p.id), allowed_mentions=SAFE_MENTIONS)
        self.bot.register_party(p)

    async def delete_voice(self, p):
        epoch = self.bot.gateway_epoch
        self.assert_fresh(epoch)
        channels = await self.fetch_voice_channels()
        self.assert_fresh(epoch)
        matches = self.matching_voices(p, channels)
        if not p.voice_id and p.voice_creation_name and p.voice_create_started:
            matches = await self.recover_named_voices(p, channels, closing=True)
            self.assert_fresh(epoch)
        for channel in matches:
            self.assert_fresh(epoch)
            if p.close_reason == "empty" and any(c.voice_states for c in matches):
                raise DomainError("음성방에 참가자가 다시 접속했습니다.")
            try:
                await channel.delete(reason=f"모집 종료 {p.id}")
            except discord.NotFound:
                pass

    async def delete_card(self, p):
        epoch = self.bot.gateway_epoch
        self.assert_fresh(epoch)
        try:
            channel = await self.guild().fetch_channel(p.text_id)
        except discord.NotFound:
            return
        self.assert_fresh(epoch)
        if not isinstance(channel, discord.TextChannel):
            raise DomainError("기록한 텍스트 채널에서만 모집 글을 삭제할 수 있습니다.")
        # Also find a successful POST whose message ID was never checkpointed.
        after = datetime.fromtimestamp(p.created_at, timezone.utc) - timedelta(seconds=5)
        async for message in channel.history(limit=None, after=after, oldest_first=False):
            self.assert_fresh(epoch)
            if self.is_our_card(message, p):
                try:
                    await message.delete()
                except discord.NotFound:
                    pass

    async def card_exists(self, p):
        try:
            channel = await self.guild().fetch_channel(p.text_id)
            if not isinstance(channel, discord.TextChannel):
                raise DomainError("기록한 모집 채널을 확인할 수 없습니다.")
            message = await channel.fetch_message(p.message_id)
            if not self.is_our_card(message, p):
                raise DomainError("기록한 모집 글의 소유 정보를 확인할 수 없습니다.")
            return True
        except discord.NotFound:
            return False

    async def move_member(self, p, user_id):
        guild = self.guild()
        member = guild.get_member(user_id)
        if member is None:
            member = await guild.fetch_member(user_id)
        if member.voice is None or member.voice.channel is None:
            return False
        channel = guild.get_channel(p.voice_id)
        if not isinstance(channel, discord.VoiceChannel):
            raise DomainError("모집 음성방이 없습니다.")
        if member.voice.channel.id != channel.id:
            await member.move_to(channel, reason="게임 모집 참가")
        return True

    async def send_dm(self, p, user_id, stage):
        try:
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            message = await user.send(build_dm(p, stage), allowed_mentions=SAFE_MENTIONS)
            return message.channel.id, message.id
        except (discord.Forbidden, discord.NotFound):
            raise DeliveryBlocked() from None
        except discord.HTTPException as error:
            if error.status == 429:
                raise DeliveryRetry() from None
            raise

    async def delete_dm(self, channel_id, message_id):
        try:
            channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
            if not isinstance(channel, discord.DMChannel):
                raise DomainError("기록한 개인 알림 채널에서만 DM을 삭제할 수 있습니다.")
            message = await channel.fetch_message(message_id)
            if message.author.id != self.bot.user.id:
                raise DomainError("봇이 직접 보낸 알림만 삭제할 수 있습니다.")
            await message.delete()
        except discord.NotFound:
            pass  # The recipient or a prior attempt already removed it.
