from types import SimpleNamespace

import pytest

from recruitment.config import Settings
from recruitment.domain import Party
from recruitment.ui import PartyView, RecruitmentModal, RootView, build_card, build_dm


def party():
    return Party(id="a" * 32, guild_id=1, owner_id=10, game="배그 @everyone", notes="일반",
                 capacity=4, start_at=1796452800, created_at=1796440000, participants=[10, 20],
                 waiting=[30], voice_id=60, text_id=50, message_id=70, status="open")


def test_card_displays_time_voice_and_distinguishes_waiting():
    embed = build_card(party()).to_dict()
    assert "배그" in embed["title"]
    fields = {f["name"]: f["value"] for f in embed["fields"]}
    assert "<@10>" in fields["참가자 (2/4)"]
    assert "<@20>" in fields["참가자 (2/4)"]
    assert "<@30>" in fields["대기자 (1)"]
    assert "<t:1796452800:F>" in fields["게임 시작"]
    assert "<aaa" not in str(embed)
    assert "<#{0}>".format(60) in fields["음성 채널"]


def test_dm_has_game_time_and_both_links():
    text = build_dm(party(), "before")
    assert "30분" in text
    assert "https://discord.com/channels/1/60" in text
    assert "https://discord.com/channels/1/50/70" in text
    assert "<t:1796452800:F>" in text
    assert "시작" in build_dm(party(), "start")


async def test_views_remain_persistent_and_custom_ids_do_not_collide():
    bot = SimpleNamespace()
    root = RootView(bot)
    one = PartyView(bot, "a" * 32)
    two = PartyView(bot, "b" * 32)
    assert root.is_persistent() and one.is_persistent() and two.is_persistent()
    ids = [item.custom_id for view in (root, one, two) for item in view.children]
    assert len(ids) == len(set(ids))
    assert len(one.children) == 6


async def test_other_game_modal_fits_five_inputs_and_has_start_time():
    modal = RecruitmentModal(SimpleNamespace(), 10, "other")
    assert len(modal.children) == 5
    assert modal.game_input is not None
    assert modal.date_input is not None
    assert modal.time_input is not None
    regular = RecruitmentModal(SimpleNamespace(), 10, "배그")
    assert len(regular.children) == 4


def test_settings_require_a_single_target_guild_and_bound_runtime(monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "not-a-real-token")
    monkeypatch.setenv("DISCORD_GUILD_ID", "1")
    monkeypatch.setenv("BOT_RUN_MINUTES", "330")
    settings = Settings.from_env()
    assert settings.guild_id == 1 and settings.run_minutes == 330
    assert "not-a-real-token" not in repr(settings)
    monkeypatch.setenv("BOT_RUN_MINUTES", "999999")
    with pytest.raises(ValueError):
        Settings.from_env()
    monkeypatch.setenv("BOT_RUN_MINUTES", "330")
    monkeypatch.setenv("DISCORD_GUILD_ID", "")
    with pytest.raises(ValueError):
        Settings.from_env()


async def test_non_owner_cannot_use_create_modal_session():
    modal = RecruitmentModal(SimpleNamespace(), 10, "배그")
    delivered = []

    async def send(text, **kwargs):
        delivered.append(text)

    interaction = SimpleNamespace(user=SimpleNamespace(id=20), guild_id=1,
                                  response=SimpleNamespace(send_message=send))
    assert await modal.interaction_check(interaction) is False
    assert delivered
