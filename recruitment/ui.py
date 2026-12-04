import logging
import time
from datetime import datetime, timedelta

import discord

from .domain import KST, DomainError, Party, parse_capacity, parse_start

LOG = logging.getLogger(__name__)
GAMES = ["롤", "배그", "발로란트", "로아", "기타 게임"]
SAFE_MENTIONS = discord.AllowedMentions.none()


def safe(text):
    return discord.utils.escape_markdown(discord.utils.escape_mentions(str(text)))


def names(users):
    text = "\n".join(f"<@{u}>" for u in users) or "없음"
    if len(text) > 1000:
        shown = text[:950].rsplit("\n", 1)[0]
        return shown + f"\n외 {len(users) - shown.count(chr(10)) - 1}명"
    return text


def build_card(p: Party):
    embed = discord.Embed(title=f"📣 {safe(p.game)} 모집", color=0x5865F2,
                          description=safe(p.notes) or "특이사항 없음")
    embed.add_field(name="음성 채널", value=f"<#{p.voice_id}>" if p.voice_id else "준비 중", inline=True)
    embed.add_field(name="모집자", value=f"<@{p.owner_id}>", inline=True)
    embed.add_field(name="게임 시작", value=f"<t:{int(p.start_at)}:F> · <t:{int(p.start_at)}:R>", inline=False)
    embed.add_field(name=f"참가자 ({len(p.participants)}/{p.capacity or '제한 없음'})",
                    value=names(p.participants), inline=False)
    embed.add_field(name=f"대기자 ({len(p.waiting)})", value=names(p.waiting), inline=False)
    embed.add_field(name="안내", value="참가하면 접속 중인 음성 채널에서 이 방으로 이동합니다.\n"
                    "시작 30분 전·시작 시각 DM 발송 · DM을 허용해 주세요.\n"
                    "사용 후 전원이 나가면 10초 뒤 음성방과 모집 글이 삭제됩니다.", inline=False)
    embed.set_footer(text=f"모집 ID: {p.id}")
    return embed


def build_dm(p: Party, stage: str):
    heading = "게임 시작 30분 전입니다!" if stage == "before" else "게임 시작 시간입니다!"
    return (f"🎮 **{heading}**\n게임: **{safe(p.game)}**\n시작: <t:{int(p.start_at)}:F>\n"
            f"음성 채널: https://discord.com/channels/{p.guild_id}/{p.voice_id}\n"
            f"모집 글: https://discord.com/channels/{p.guild_id}/{p.text_id}/{p.message_id}")


async def reply(interaction, text):
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True, allowed_mentions=SAFE_MENTIONS)
    else:
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=SAFE_MENTIONS)


def allowed_guild(bot, interaction):
    return interaction.guild_id == bot.settings.guild_id and interaction.guild is not None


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

    @discord.ui.button(label="📝 모집 글 작성하기", style=discord.ButtonStyle.primary,
                       custom_id="recruit:open:v1")
    async def create(self, interaction, button):
        config = self.bot.store.get_config("setup")
        if not config:
            raise DomainError("관리자가 먼저 /모집설정을 실행해 주세요.")
        await interaction.response.send_message("모집할 게임을 선택하세요.",
                                               view=GameView(self.bot, interaction.user.id), ephemeral=True)


class GameView(SafeView):
    def __init__(self, bot, user_id):
        super().__init__(bot, timeout=120)
        self.user_id = user_id
        menu = discord.ui.Select(placeholder="게임 선택", options=[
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
        await interaction.response.send_modal(RecruitmentModal(self.bot, self.user_id, value))


class RecruitmentModal(discord.ui.Modal):
    def __init__(self, bot, user_id, game, party=None):
        super().__init__(title="모집 글 수정" if party else "모집 글 작성", timeout=300)
        self.bot, self.user_id, self.game, self.party_id = bot, user_id, game, party.id if party else None
        self.game_input = None
        if game == "other":
            self.game_input = discord.ui.TextInput(label="게임 이름", max_length=80)
            self.add_item(self.game_input)
        self.notes_input = discord.ui.TextInput(label="특이사항", style=discord.TextStyle.paragraph,
                                               placeholder="예: 일반이나 경쟁전 하실 분", required=False,
                                               max_length=500, default=party.notes if party else None)
        self.capacity_input = discord.ui.TextInput(label="인원 (모집자 포함, 비우면 제한 없음)", required=False,
                                                  placeholder="예: 4", max_length=2,
                                                  default=str(party.capacity) if party and party.capacity else None)
        start = datetime.fromtimestamp(party.start_at, KST) if party else datetime.now(KST) + timedelta(hours=1)
        self.date_input = discord.ui.TextInput(label="게임 시작 날짜 (한국 시간)", placeholder="YYYY-MM-DD",
                                              default=start.strftime("%Y-%m-%d"), max_length=10)
        self.time_input = discord.ui.TextInput(label="게임 시작 시각 (한국 시간, 24시간제)", placeholder="예: 21:00",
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
            await reply(interaction, f"모집 글을 저장했습니다. https://discord.com/channels/{p.guild_id}/{p.text_id}/{p.message_id}")
        except Exception as error:
            await report_error(interaction, error)

    async def on_error(self, interaction, error):
        await report_error(interaction, error)


class PartyView(SafeView):
    def __init__(self, bot, party_id):
        super().__init__(bot, timeout=None)
        self.party_id = party_id
        definitions = [("✅ 참가", "join", discord.ButtonStyle.success, 0),
                       ("✋ 대기", "wait", discord.ButtonStyle.primary, 0),
                       ("❌ 취소", "leave", discord.ButtonStyle.danger, 0),
                       ("✏️ 수정", "edit", discord.ButtonStyle.secondary, 1),
                       ("🗑️ 삭제", "delete", discord.ButtonStyle.secondary, 1),
                       ("🔊 음성 채널 이동", "move", discord.ButtonStyle.secondary, 1)]
        for label, action, style, row in definitions:
            button = discord.ui.Button(label=label, style=style, row=row,
                                       custom_id=f"recruit:{party_id}:{action}")

            async def callback(interaction, selected=action):
                await self.action(interaction, selected)

            button.callback = callback
            self.add_item(button)

    async def action(self, interaction, action):
        p = self.bot.service.get_open(self.party_id)
        if action == "edit":
            if interaction.user.id != p.owner_id:
                raise DomainError("작성자만 수정할 수 있습니다.")
            await interaction.response.send_modal(RecruitmentModal(self.bot, p.owner_id, p.game, p))
            return
        if action == "delete":
            if interaction.user.id != p.owner_id:
                raise DomainError("작성자만 삭제할 수 있습니다.")
            await interaction.response.send_message("모집 글과 전용 음성방을 삭제하고 예약 알림을 취소할까요? "
                                                   "방에 사람이 있으면 연결이 끊어집니다.",
                                                   view=DeleteView(self.bot, p.id, p.owner_id), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        if action == "move":
            if interaction.user.id not in p.participants:
                raise DomainError("먼저 참가 버튼으로 정식 참가해 주세요.")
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
            text = "참가했습니다." + (" 음성 채널로 이동했습니다." if moved else
                    f"\n음성 채널: https://discord.com/channels/{p.guild_id}/{p.voice_id}")
        await reply(interaction, text)


class DeleteView(SafeView):
    def __init__(self, bot, party_id, owner_id):
        super().__init__(bot, timeout=60)
        self.party_id, self.owner_id = party_id, owner_id

    @discord.ui.button(label="삭제 확인", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if interaction.user.id != self.owner_id:
            raise DomainError("작성자만 삭제할 수 있습니다.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        p = await self.bot.service.close(self.party_id, interaction.user.id)
        await reply(interaction, "모집을 종료했습니다." if p.status == "closed" else
                    "모집을 종료했습니다. 권한 또는 연결 문제로 남은 자원 삭제를 재시도하고 있습니다.")
        self.stop()
