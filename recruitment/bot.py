import asyncio
import contextlib
import logging
import os
import time

import discord
from discord import app_commands

import state_sync

from .adapter import DiscordAdapter
from .config import Settings
from .domain import DomainError
from .service import Service
from .store import Store
from .ui import SAFE_MENTIONS, PartyView, RootView, build_lobby, reply, report_error

LOG = logging.getLogger(__name__)


class RecruitBot(discord.Client):
    def __init__(self, settings: Settings, store: Store):
        intents = discord.Intents.none()
        intents.guilds = True
        intents.voice_states = True
        intents.guild_messages = True  # Deletion metadata only; Message Content stays off.
        super().__init__(intents=intents, allowed_mentions=SAFE_MENTIONS,
                         member_cache_flags=discord.MemberCacheFlags.from_intents(intents))
        self.settings, self.store = settings, store
        self.synchronized = self.voice_snapshot_ready = False
        self.gateway_available = False
        self.gateway_epoch = 0
        self.api = DiscordAdapter(self)
        self.service = Service(store, self.api, self.checkpoint, settings.guild_id)
        self.tree = app_commands.CommandTree(self)
        self.tree.on_error = self.command_error
        self.loop_task = None
        self._checkpoint_lock = asyncio.Lock()
        self._last_checkpoint = time.monotonic()

    async def checkpoint(self):
        if os.environ.get("GITHUB_ACTIONS") == "true":
            async with self._checkpoint_lock:
                key = state_sync.environment_key()
                writer = asyncio.create_task(asyncio.to_thread(state_sync.save, self.store.path.parent, key))
                try:
                    await asyncio.shield(writer)
                except asyncio.CancelledError:
                    # to_thread keeps running after cancellation. Drain it while
                    # still holding the lock before a shutdown snapshot can start.
                    await writer
                    raise
        self._last_checkpoint = time.monotonic()

    def register_party(self, p):
        if p.message_id and p.status == "open":
            self.add_view(PartyView(self, p.id), message_id=p.message_id)

    def require_manager(self, interaction):
        if interaction.guild_id != self.settings.guild_id or interaction.guild is None:
            raise DomainError("설정한 서버에서만 사용할 수 있습니다.")
        if not interaction.permissions.manage_guild:
            raise DomainError("서버 관리 권한이 필요합니다.")

    async def setup_hook(self):
        self.add_view(RootView(self))
        for p in self.store.active():
            self.register_party(p)

        @app_commands.command(name="모집설정", description="모집 채널과 임시 음성방 카테고리를 설정합니다.")
        @app_commands.default_permissions(manage_guild=True)
        @app_commands.guild_only()
        @app_commands.describe(채널="모집 글을 게시할 텍스트 채널", 카테고리="전용 음성방을 생성할 카테고리")
        async def setup(interaction: discord.Interaction, 채널: discord.TextChannel,
                        카테고리: discord.CategoryChannel):
            self.require_manager(interaction)
            if 채널.guild.id != self.settings.guild_id or 카테고리.guild.id != self.settings.guild_id:
                raise DomainError("같은 서버의 채널과 카테고리를 선택하세요.")
            await interaction.response.defer(ephemeral=True, thinking=True)
            me = interaction.guild.me
            text_perms, voice_perms = 채널.permissions_for(me), 카테고리.permissions_for(me)
            if not all((text_perms.view_channel, text_perms.send_messages, text_perms.embed_links,
                        text_perms.read_message_history, voice_perms.view_channel,
                        voice_perms.manage_channels, voice_perms.connect, voice_perms.move_members)):
                raise DomainError("봇에 채널 보기·메시지 보내기·링크 임베드·메시지 기록 보기·"
                                  "카테고리 채널 관리·연결·멤버 이동 권한을 주세요.")
            async with self.service.lock:
                previous = self.store.get_config("setup", {})
                panel_id = self.store.get_config("panel_id") if previous.get("text_id") == 채널.id else None
                self.store.set_config("setup", {"text_id": 채널.id, "category_id": 카테고리.id})
                await self.service.persist()
                panel = None
                if panel_id:
                    try:
                        candidate = await 채널.fetch_message(panel_id)
                        if candidate.author.id == self.user.id:
                            panel = candidate
                    except discord.NotFound:
                        pass
                if panel:
                    await panel.edit(embed=build_lobby(), view=RootView(self), allowed_mentions=SAFE_MENTIONS)
                else:
                    panel = await 채널.send(embed=build_lobby(), view=RootView(self), allowed_mentions=SAFE_MENTIONS)
                self.store.set_config("panel_id", panel.id)
                await self.service.persist()
            await reply(interaction, f"🎈 {채널.mention}에 파티 게시판을 준비했어요!", delete_after=5)

        @app_commands.command(name="모집정리", description="관리자가 특정 모집을 종료하고 자원을 정리합니다.")
        @app_commands.default_permissions(manage_guild=True)
        @app_commands.guild_only()
        @app_commands.describe(모집id="카드 맨 아래의 파티 번호 또는 기존 모집 ID")
        async def cleanup(interaction: discord.Interaction, 모집id: str):
            self.require_manager(interaction)
            await interaction.response.defer(ephemeral=True, thinking=True)
            p = await self.service.close(모집id, interaction.user.id, administrator=True)
            await interaction.followup.send("모집을 종료했습니다." if p.status == "closed" else
                                            "모집을 종료했고 남은 자원 삭제를 재시도합니다.", ephemeral=True)

        target = discord.Object(id=self.settings.guild_id)
        self.tree.add_command(setup, guild=target, override=True)
        self.tree.add_command(cleanup, guild=target, override=True)
        if self.settings.sync_commands or self.store.get_config("commands_version") != 1:
            await self.tree.sync(guild=target)
            self.store.set_config("commands_version", 1)
            await self.checkpoint()
            LOG.info("대상 서버의 모집 명령 등록 완료")
        self.loop_task = asyncio.create_task(self.worker(), name="recruitment-jobs")

    async def command_error(self, interaction, error):
        await report_error(interaction, getattr(error, "original", error))

    async def synchronize(self):
        if not self.live_gateway():
            return
        epoch = self.gateway_epoch
        self.synchronized = False
        self.voice_snapshot_ready = True
        await self.service.resynchronize()
        if epoch != self.gateway_epoch or not self.live_gateway():
            self.voice_snapshot_ready = False
            return
        self.synchronized = True
        LOG.info("음성 상태 동기화 완료; 모집 버튼과 예약 작업 처리 시작")
        await self.refresh_lobby()

    async def refresh_lobby(self):
        if self.store.get_config("ui_revision") == 4 or not self.live_gateway():
            return
        config = self.store.get_config("setup")
        if not config:
            return
        try:
            async with self.service.lock:
                for p in self.store.active():
                    if p.status == "open":
                        p.card_dirty = True
                        self.store.save(p)
                channel = self.get_guild(self.settings.guild_id).get_channel(config["text_id"])
                if not isinstance(channel, discord.TextChannel):
                    return
                panel = None
                panel_id = self.store.get_config("panel_id")
                if panel_id:
                    try:
                        candidate = await channel.fetch_message(panel_id)
                        if candidate.author.id == self.user.id:
                            panel = candidate
                    except discord.NotFound:
                        pass
                if panel:
                    await panel.edit(embed=build_lobby(), view=RootView(self), allowed_mentions=SAFE_MENTIONS)
                else:
                    panel = await channel.send(embed=build_lobby(), view=RootView(self), allowed_mentions=SAFE_MENTIONS)
                    self.store.set_config("panel_id", panel.id)
                self.store.set_config("ui_revision", 4)
                await self.checkpoint()
        except Exception as error:
            LOG.warning("파티 게시판 디자인 갱신 실패: %s", type(error).__name__)

    async def on_ready(self):
        self.gateway_available = True
        await self.synchronize()

    async def on_resumed(self):
        self.gateway_available = True
        await self.synchronize()

    async def on_disconnect(self):
        self.gateway_available = False
        self.gateway_epoch += 1
        self.synchronized = self.voice_snapshot_ready = False

    def live_gateway(self):
        guild = self.get_guild(self.settings.guild_id)
        return bool(self.gateway_available and self.ws and self.ws.open and guild
                    and not guild.unavailable and not self.is_closed())

    async def on_guild_unavailable(self, guild):
        if guild.id == self.settings.guild_id:
            await self.on_disconnect()

    async def on_guild_available(self, guild):
        if guild.id == self.settings.guild_id and self.is_ready():
            self.gateway_available = True
            await self.synchronize()

    async def on_voice_state_update(self, member, before, after):
        if member.guild.id != self.settings.guild_id or not self.live_gateway():
            return
        if after.channel and (not before.channel or before.channel.id != after.channel.id):
            self.service.note_voice_entry(after.channel.id)
        channels = {c.id for c in (before.channel, after.channel) if c}
        for channel_id in channels:
            try:
                await self.service.voice_changed(channel_id)
            except Exception as error:
                LOG.warning("입퇴장 상태 기록 재시도: %s", type(error).__name__)

    async def on_raw_message_delete(self, payload):
        if payload.guild_id != self.settings.guild_id:
            return
        try:
            await self.service.message_deleted(payload.channel_id, payload.message_id)
        except Exception as error:
            LOG.warning("모집 글 삭제 반영 재시도: %s", type(error).__name__)

    async def on_raw_bulk_message_delete(self, payload):
        if payload.guild_id != self.settings.guild_id:
            return
        for message_id in payload.message_ids:
            try:
                await self.service.message_deleted(payload.channel_id, message_id)
            except Exception as error:
                LOG.warning("모집 글 일괄 삭제 반영 재시도: %s", type(error).__name__)

    async def worker(self):
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                await self.service.tick()
                if self.live_gateway() and not self.synchronized:
                    await self.synchronize()
                if time.monotonic() - self._last_checkpoint >= 30:
                    async with self.service.lock:
                        await self.checkpoint()
            except Exception as error:
                LOG.warning("백그라운드 작업 재시도: %s", type(error).__name__)
            await asyncio.sleep(5)

    async def close(self):
        if self.loop_task and self.loop_task is not asyncio.current_task():
            self.loop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.loop_task
        # Disconnect first: don't accept new changes while taking the last snapshot.
        await super().close()
        async with self.service.lock:
            await self.checkpoint()
