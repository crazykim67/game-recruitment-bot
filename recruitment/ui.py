import logging
import time
from datetime import datetime, timedelta

import discord

from .domain import KST, DomainError, Party, parse_capacity, parse_start

LOG = logging.getLogger(__name__)
GAMES = ["롤", "배그", "발로란트", "로아", "기타 게임"]
SAFE_MENTIONS = discord.AllowedMentions.none()
PARTY_COLOR = 0xF7B267


def safe(text):
    return discord.utils.escape_markdown(discord.utils.escape_mentions(str(text)))


def names(users):
    text = "\n".join(f"<@{u}>" for u in users) or "없음"
    if len(text) > 1000:
        shown = text[:950].rsplit("\n", 1)[0]
        return shown + f"\n외 {len(users) - shown.count(chr(10)) - 1}명"
    return text


def build_card(p: Party, now=None):
    now = time.time() if now is None else now
    embed = discord.Embed(title=f"🎮 {safe(p.game)} · 같이 놀 사람!", color=PARTY_COLOR,
                          description=f"**{safe(p.notes)}**" if p.notes.strip() else "편하게 들어와요. 한 판 같이 놀아요!",
                          url=f"https://discord.com/channels/{p.guild_id}/{p.voice_id or p.text_id}?party={p.id}")
    embed.set_author(name="모여라, 게임 친구들 🎈")
    appointment = f"<t:{int(p.start_at)}:F>"
    if now < p.start_at:
        appointment += f"\n<t:{int(p.start_at)}:R>"
    embed.add_field(name="🗓️ 우리 약속", value=appointment, inline=False)
    embed.add_field(name="🧸 방장", value=f"<@{p.owner_id}>", inline=True)
    capacity = f"{len(p.participants)} / {p.capacity}명" if p.capacity is not None else "제한없음"
    embed.add_field(name="🍰 모이는 중", value=f"**{capacity}**", inline=True)
    voice = f"<#{p.voice_id}>" if p.voice_id else "시작 30분 전에 열려요!"
    embed.add_field(name="🎧 우리 아지트", value=voice, inline=True)
    embed.add_field(name="🐾 함께하는 친구", value=names(p.participants), inline=True)
    embed.add_field(name="🍿 기다리는 친구", value=names(p.waiting), inline=True)
    number = f"파티 #{p.room_number}" if p.room_number else "파티 모집"
    embed.set_footer(text=f"{number} · 남은 시작 알림은 DM으로 알려드려요")
    return embed


def build_lobby():
    embed = discord.Embed(title="오늘은 뭐 하고 놀까요? 🎈", color=PARTY_COLOR,
                          description="같이할 친구가 필요하면 파티를 열어 봐요.\n"
                          "게임과 약속 시간만 정하면 준비 끝!\n\n"
                          "🎧 음성방은 **시작 30분 전**에 열려요.\n"
                          "💌 합류한 친구에게는 **30분 전 · 시작할 때** 알려드려요.\n"
                          "🧹 모두 돌아가면 음성방과 파티 글도 정리해요.")
    embed.set_footer(text="파티 합류는 아래 모집 카드에서 · DM 수신을 켜 주세요")
    return embed


def build_dm(p: Party, stage: str):
    heading = "30분 뒤에 우리 파티 시작해요!" if stage == "before" else "지금 파티 시작해요!"
    title = f"\n파티: **{safe(p.notes)}**" if p.notes.strip() else ""
    return (f"💌 **{heading}**\n게임: **{safe(p.game)}**{title}\n시작: <t:{int(p.start_at)}:F>\n"
            f"음성 채널: https://discord.com/channels/{p.guild_id}/{p.voice_id}\n"
            f"모집 글: https://discord.com/channels/{p.guild_id}/{p.text_id}/{p.message_id}")


async def reply(interaction, text, *, delete_after=5):
    if interaction.response.is_done():
        message = await interaction.followup.send(text, ephemeral=True, allowed_mentions=SAFE_MENTIONS, wait=True)
        if delete_after is not None:
            await message.delete(delay=delete_after)
    else:
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=SAFE_MENTIONS,
                                                delete_after=delete_after)


async def clear_source(source):
    if source is not None:
        try:
            await source.delete_original_response()
        except discord.HTTPException:
            pass


def allowed_guild(bot, interaction):
    return interaction.guild_id == bot.settings.guild_id and interaction.guild is not None


def is_manager(interaction):
    permissions = getattr(interaction, "permissions", None)
    return bool(getattr(permissions, "manage_guild", False) or getattr(permissions, "administrator", False))


async def report_error(interaction, error):
    if isinstance(error, DomainError):
        await reply(interaction, str(error))
    else:
        LOG.warning("상호작용 처리 실패: %s", type(error).__name__)
        await reply(interaction, "처리를 마치지 못했습니다. 봇의 권한과 Actions 실행 기록을 확인하세요. "
                    "이미 저장된 작업은 복구를 시도합니다.")


class SafeView(discord.ui.View):
    def __init__(self, bot, **kwargs):
        super().__init__(**kwargs)
        self.bot = bot

    async def interaction_check(self, interaction):
        if not allowed_guild(self.bot, interaction):
            await reply(interaction, "설정된 서버에서만 사용할 수 있습니다.")
            return False
        return True

    async def on_error(self, interaction, error, item):
        await report_error(interaction, error)


class RootView(SafeView):
    def __init__(self, bot):
        super().__init__(bot, timeout=None)

    @discord.ui.button(label="🎈 새 파티 열기", style=discord.ButtonStyle.success,
                       custom_id="recruit:open:v1")
    async def create(self, interaction, button):
        config = self.bot.store.get_config("setup")
        if not config:
            raise DomainError("관리자가 먼저 /모집설정을 실행해 주세요.")
        await interaction.response.send_message("어떤 게임으로 모일까요? 🍀",
                                               view=GameView(self.bot, interaction.user.id, source=interaction),
                                               ephemeral=True)


class GameView(SafeView):
    def __init__(self, bot, user_id, source=None):
        super().__init__(bot, timeout=120)
        self.user_id = user_id
        self.source = source
        menu = discord.ui.Select(placeholder="오늘 같이 놀 게임은…", options=[
            discord.SelectOption(label=g, value="other" if g == "기타 게임" else g) for g in GAMES])
        menu.callback = self.select_game
        self.add_item(menu)

    async def interaction_check(self, interaction):
        if interaction.user.id != self.user_id:
            await reply(interaction, "본인의 모집 작성 버튼을 눌러 주세요.")
            return False
        return await super().interaction_check(interaction)

    async def select_game(self, interaction):
        value = interaction.data["values"][0]
        await interaction.response.send_modal(RecruitmentModal(self.bot, self.user_id, value, source=self.source))

    async def on_timeout(self):
        await clear_source(self.source)


class RecruitmentModal(discord.ui.Modal):
    def __init__(self, bot, user_id, game, party=None, source=None):
        super().__init__(title="파티 약속 바꾸기" if party else "우리 파티 만들기 🎈", timeout=300)
        self.bot, self.user_id, self.game, self.party_id = bot, user_id, game, party.id if party else None
        self.source = source
        self.game_input = None
        if game == "other":
            self.game_input = discord.ui.TextInput(label="게임 이름", max_length=80)
            self.add_item(self.game_input)
        self.notes_input = discord.ui.TextInput(label="특이사항 · 앞 100자가 음성방 이름이 돼요", style=discord.TextStyle.paragraph,
                                               placeholder="예: 퇴근하고 가볍게 한 판", required=False,
                                               max_length=500, default=party.notes if party else None)
        self.capacity_input = discord.ui.TextInput(label="함께할 인원 (나 포함, 비우면 제한 없음)", required=False,
                                                  placeholder="예: 4", max_length=2,
                                                  default=str(party.capacity) if party and party.capacity else None)
        start = datetime.fromtimestamp(party.start_at, KST) if party else datetime.now(KST) + timedelta(hours=1)
        self.date_input = discord.ui.TextInput(label="만나는 날짜 (한국 시간)", placeholder="YYYY-MM-DD",
                                              default=start.strftime("%Y-%m-%d"), max_length=10)
        self.time_input = discord.ui.TextInput(label="시작 시각 (한국 시간, 24시간제)", placeholder="예: 21:00",
                                              default=start.strftime("%H:%M"), max_length=5)
        for item in (self.notes_input, self.capacity_input, self.date_input, self.time_input):
            self.add_item(item)

    async def interaction_check(self, interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("본인이 연 모집 작성창에서만 제출할 수 있습니다.", ephemeral=True)
            return False
        return allowed_guild(self.bot, interaction)

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            now = time.time()
            start = parse_start(self.date_input.value, self.time_input.value, now)
            capacity = parse_capacity(self.capacity_input.value)
            if self.party_id:
                p = await self.bot.service.update(self.party_id, interaction.user.id, self.notes_input.value,
                                                  capacity, start, now)
            else:
                config = self.bot.store.get_config("setup")
                if not config:
                    raise DomainError("관리자가 먼저 /모집설정을 실행해 주세요.")
                p = await self.bot.service.create(owner_id=interaction.user.id,
                                                  game=self.game_input.value if self.game_input else self.game,
                                                  notes=self.notes_input.value, capacity=capacity, start_at=start,
                                                  text_id=config["text_id"], category_id=config["category_id"], now=now)
                self.bot.register_party(p)
            await clear_source(self.source)
            await reply(interaction, f"🎉 파티 약속을 저장했어요! https://discord.com/channels/{p.guild_id}/{p.text_id}/{p.message_id}",
                        delete_after=5)
        except Exception as error:
            await report_error(interaction, error)

    async def on_error(self, interaction, error):
        await report_error(interaction, error)


class PartyView(SafeView):
    def __init__(self, bot, party_id):
        super().__init__(bot, timeout=None)
        self.party_id = party_id
        definitions = [("🐾 파티 합류", "join", discord.ButtonStyle.success, 0),
                       ("🍿 기다릴게요", "wait", discord.ButtonStyle.secondary, 0),
                       ("다음에 만나요", "leave", discord.ButtonStyle.secondary, 0),
                       ("약속 바꾸기", "edit", discord.ButtonStyle.secondary, 1),
                       ("파티 닫기", "delete", discord.ButtonStyle.danger, 1),
                       ("🎧 아지트로", "move", discord.ButtonStyle.primary, 1)]
        for label, action, style, row in definitions:
            button = discord.ui.Button(label=label, style=style, row=row,
                                       custom_id=f"recruit:{party_id}:{action}")

            async def callback(interaction, selected=action):
                await self.action(interaction, selected)

            button.callback = callback
            self.add_item(button)

    async def action(self, interaction, action):
        p = self.bot.service.get_open(self.party_id)
        if action == "join" and interaction.user.id in p.participants:
            await reply(interaction, "이미 참가하셨습니다.")
            return
        full = p.capacity is not None and len(p.participants) >= p.capacity
        if interaction.user.id in p.waiting and (action == "wait" or (action == "join" and full)):
            await reply(interaction, "이미 대기 중입니다.")
            return
        if action == "edit":
            if interaction.user.id != p.owner_id:
                raise DomainError("작성자만 수정할 수 있습니다.")
            await interaction.response.send_modal(RecruitmentModal(self.bot, p.owner_id, p.game, p))
            return
        if action == "delete":
            if interaction.user.id != p.owner_id and not is_manager(interaction):
                raise DomainError("작성자 또는 서버 관리자만 삭제할 수 있습니다.")
            await interaction.response.send_message("모집 글과 전용 음성방을 삭제하고 예약 알림을 취소할까요? "
                                                   "방에 사람이 있으면 연결이 끊어집니다.",
                                                   view=DeleteView(self.bot, p.id, p.owner_id, source=interaction,
                                                                   requester_id=interaction.user.id),
                                                   ephemeral=True, delete_after=60)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        if action == "move":
            if interaction.user.id not in p.participants:
                raise DomainError("먼저 참가 버튼으로 정식 참가해 주세요.")
            if not p.voice_id:
                await reply(interaction, "🎧 아지트는 시작 30분 전에 열려요. 그때 DM으로 알려드릴게요!")
                return
            moved = await self.bot.api.move_member(p, interaction.user.id)
            await reply(interaction, "음성 채널로 이동했습니다." if moved else
                        f"음성 채널에 먼저 접속하거나 아래 링크로 들어와 주세요.\n"
                        f"https://discord.com/channels/{p.guild_id}/{p.voice_id}")
            return
        p, moved = await self.bot.service.membership(p.id, interaction.user.id, action)
        if action == "leave":
            text = "참가·대기를 취소했습니다."
        elif interaction.user.id in p.waiting:
            text = f"대기 {p.waiting.index(interaction.user.id) + 1}번으로 등록했습니다. 대기 중에는 시작 DM을 보내지 않습니다."
        else:
            text = "🐾 파티에 합류했어요!"
            if moved:
                text += " 음성방으로 이동했어요."
            elif p.voice_id:
                text += f"\n아지트: https://discord.com/channels/{p.guild_id}/{p.voice_id}"
            else:
                text += "\n아지트는 시작 30분 전에 열려요. DM으로 알려드릴게요!"
        await reply(interaction, text)


class DeleteView(SafeView):
    def __init__(self, bot, party_id, owner_id, source=None, requester_id=None):
        super().__init__(bot, timeout=60)
        self.party_id, self.owner_id = party_id, owner_id
        self.source = source
        self.requester_id = owner_id if requester_id is None else requester_id
        self.handled = False

    async def on_timeout(self):
        await clear_source(self.source)

    @discord.ui.button(label="삭제 확인", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if interaction.user.id != self.requester_id:
            raise DomainError("본인이 연 삭제 확인창에서만 처리할 수 있습니다.")
        if interaction.user.id != self.owner_id and not is_manager(interaction):
            raise DomainError("작성자 또는 서버 관리자만 삭제할 수 있습니다.")
        if self.handled:
            await reply(interaction, "이미 처리 중인 요청입니다.")
            return
        self.handled = True
        await interaction.response.defer(ephemeral=True, thinking=True)
        await clear_source(self.source)
        try:
            p = await self.bot.service.close(self.party_id, interaction.user.id,
                                             administrator=is_manager(interaction))
            await reply(interaction, "모집을 종료했습니다." if p.status == "closed" else
                        "모집을 종료했습니다. 권한 또는 연결 문제로 남은 자원 삭제를 재시도하고 있습니다.")
        finally:
            self.stop()

    @discord.ui.button(label="취소", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        if interaction.user.id != self.requester_id:
            raise DomainError("본인이 연 삭제 확인창에서만 취소할 수 있습니다.")
        if self.handled:
            await reply(interaction, "이미 처리 중인 요청입니다.")
            return
        self.handled = True
        await interaction.response.defer()
        await clear_source(self.source)
        self.stop()
