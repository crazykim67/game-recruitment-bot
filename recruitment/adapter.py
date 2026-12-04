import re
from datetime import datetime, timedelta, timezone

import discord

from .domain import DomainError
from .service import DeliveryBlocked, DeliveryRetry
from .ui import SAFE_MENTIONS, PartyView, build_card, build_dm


class DiscordAdapter:
    def __init__(self, bot):
        self.bot = bot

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
        game = re.sub(r"[\r\n@#]", "", p.game).strip()[:55] or "게임"
        return f"{game}-{p.id}"

    def matching_voices(self, p, channels):
        ids = {p.voice_id, *p.extra_voice_ids} - {0}
        return [c for c in channels if isinstance(c, discord.VoiceChannel) and
                (c.id in ids or (c.category_id == p.category_id and c.name == self.voice_name(p)))]

    async def voice_exists(self, p):
        return isinstance(self.guild().get_channel(p.voice_id), discord.VoiceChannel)

    async def ensure_voice(self, p):
        epoch = self.bot.gateway_epoch
        self.assert_fresh(epoch)
        guild = self.guild()
        category = guild.get_channel(p.category_id)
        if not isinstance(category, discord.CategoryChannel):
            raise DomainError("음성방 카테고리가 없습니다. 관리자가 /모집설정을 다시 실행해야 합니다.")
        channels = await guild.fetch_channels()
        self.assert_fresh(epoch)
        matches = self.matching_voices(p, channels)
        if not matches:
            created = await guild.create_voice_channel(self.voice_name(p), category=category,
                                                       reason=f"게임 모집 {p.id}")
            # The HTTP client may retry an ambiguous POST. Reconcile all tagged
            # rooms without deleting one that somebody may already have entered.
            channels = await guild.fetch_channels()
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
        return (message.author.id == self.bot.user.id and message.embeds
                and message.embeds[0].footer.text == f"모집 ID: {p.id}")

    async def ensure_card(self, p):
        channel = self.text_channel(p)
        if p.message_id:
            try:
                message = await channel.fetch_message(p.message_id)
                if not self.is_our_card(message, p):
                    raise DomainError("저장된 메시지는 봇이 만든 모집 글이 아닙니다.")
                return message.id
            except discord.NotFound:
                pass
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
            p.message_id = 0
            p.message_id = await self.ensure_card(p)
            self.bot.register_party(p)
            return
        await message.edit(embed=build_card(p), view=PartyView(self.bot, p.id), allowed_mentions=SAFE_MENTIONS)
        self.bot.register_party(p)

    async def delete_voice(self, p):
        epoch = self.bot.gateway_epoch
        self.assert_fresh(epoch)
        channels = await self.guild().fetch_channels()
        self.assert_fresh(epoch)
        matches = self.matching_voices(p, channels)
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
            await user.send(build_dm(p, stage), allowed_mentions=SAFE_MENTIONS)
        except (discord.Forbidden, discord.NotFound):
            raise DeliveryBlocked() from None
        except discord.HTTPException as error:
            if error.status == 429:
                raise DeliveryRetry() from None
            raise
