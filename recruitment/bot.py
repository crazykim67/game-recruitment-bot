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
from .ui import SAFE_MENTIONS, PartyView, RootView, report_error

LOG = logging.getLogger(__name__)


class RecruitBot(discord.Client):
    def __init__(self, settings: Settings, store: Store):
        intents = discord.Intents.none()
        intents.guilds = True
        intents.voice_states = True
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
                self.store.set_config("setup", {"text_id": 채널.id, "category_id": 카테고리.id})
                await self.service.persist()
                embed = discord.Embed(title="📋 멤버 모집", color=0x5865F2,
                                      description="아래 버튼을 눌러 모집 글을 작성하세요.\n\n"
                                      "1️⃣ 게임을 선택합니다.\n"
                                      "2️⃣ 특이사항·인원·게임 시작 날짜와 시각(한국 시간)을 입력합니다.\n"
                                      "3️⃣ 참가 버튼으로 모집 전용 음성방에 모입니다.\n\n"
                                      "정식 참가자에게 시작 30분 전·시작 시각에 DM을 보냅니다.\n"
                                      "사용하던 방에서 전원이 나가면 방과 모집 글을 자동 삭제합니다.")
                panel = await 채널.send(embed=embed, view=RootView(self), allowed_mentions=SAFE_MENTIONS)
                self.store.set_config("panel_id", panel.id)
                await self.service.persist()
            await interaction.followup.send(f"{채널.mention}에 모집 안내를 게시했습니다.", ephemeral=True)

        @app_commands.command(name="모집정리", description="관리자가 특정 모집을 종료하고 자원을 정리합니다.")
        @app_commands.default_permissions(manage_guild=True)
        @app_commands.guild_only()
        @app_commands.describe(모집id="모집 카드 맨 아래에 표시된 32자리 모집 ID")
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
