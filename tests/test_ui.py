from types import SimpleNamespace

import pytest

from recruitment.config import Settings
from recruitment.domain import Party
from recruitment.ui import GameView, PartyView, RecruitmentModal, RootView, build_card, build_dm, reply


def party():
    return Party(id="a" * 32, guild_id=1, owner_id=10, game="배그 @everyone", notes="일반",
                 capacity=4, start_at=1796452800, created_at=1796440000, participants=[10, 20],
                 waiting=[30], voice_id=60, text_id=50, message_id=70, status="open")


def test_card_displays_time_voice_and_distinguishes_waiting():
    embed = build_card(party()).to_dict()
    assert "배그" in embed["title"]
    fields = [f["value"] for f in embed["fields"]]
    assert any("<@10>" in value and "<@20>" in value for value in fields)
    assert any("<@30>" in value and "<@20>" not in value for value in fields)
    assert any("<t:1796452800:F>" in value for value in fields)
    assert "<aaa" not in str(embed)
    assert any("<#60>" in value for value in fields)


def test_card_does_not_display_internal_id_but_retains_recovery_marker():
    p = party()
    embed = build_card(p).to_dict()
    assert p.id not in embed["footer"]["text"]
    assert p.id in embed["url"]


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


async def test_followup_notice_is_deleted_after_five_seconds():
    delays = []
    messages = []

    async def delete(*, delay):
        delays.append(delay)

    async def send(text, **kwargs):
        messages.append((text, kwargs))
        return SimpleNamespace(delete=delete)

    interaction = SimpleNamespace(response=SimpleNamespace(is_done=lambda: True),
                                  followup=SimpleNamespace(send=send))
    await reply(interaction, "파티가 열렸어요!", delete_after=5)
    assert delays == [5] and messages[0][1]["ephemeral"]


async def test_unsubmitted_game_selection_is_removed_on_timeout():
    deleted = []

    async def delete_original():
        deleted.append(True)

    view = GameView(SimpleNamespace(), 10, source=SimpleNamespace(delete_original_response=delete_original))
    await view.on_timeout()
    assert deleted == [True]


async def test_successful_submit_closes_game_selection_and_sets_notice_expiry():
    p = party()
    source_deleted, delays, messages = [], [], []

    async def delete_source():
        source_deleted.append(True)

    async def delete_notice(*, delay):
        delays.append(delay)

    async def send(text, **kwargs):
        messages.append(text)
        return SimpleNamespace(delete=delete_notice)

    async def defer(**kwargs):
        return

    async def create(**kwargs):
        return p

    bot = SimpleNamespace(service=SimpleNamespace(create=create),
                          store=SimpleNamespace(get_config=lambda _: {"text_id": 50, "category_id": 60}),
                          register_party=lambda _: None)
    modal = RecruitmentModal(bot, 10, "배그", source=SimpleNamespace(delete_original_response=delete_source))
    modal.date_input._value = "2099-01-01"
    modal.time_input._value = "21:00"
    modal.capacity_input._value = "4"
    modal.notes_input._value = "같이 놀아요"
    interaction = SimpleNamespace(user=SimpleNamespace(id=10),
                                  response=SimpleNamespace(defer=defer, is_done=lambda: True),
                                  followup=SimpleNamespace(send=send))
    await modal.on_submit(interaction)
    assert source_deleted == [True] and delays == [5]
    assert len(messages) == 1


async def test_ui_duplicate_join_responds_before_deferring_or_moving():
    messages = []

    async def send(text, **kwargs):
        messages.append(text)

    bot = SimpleNamespace(service=SimpleNamespace(get_open=lambda _: party()))
    interaction = SimpleNamespace(user=SimpleNamespace(id=20),
                                  response=SimpleNamespace(is_done=lambda: False, send_message=send))
    await PartyView(bot, "a" * 32).action(interaction, "join")
    assert messages == ["이미 참가하셨습니다."]


async def test_edit_keeps_existing_long_notes_instead_of_silently_truncating():
    p = party()
    p.notes = "긴 소개 내용 " * 40
    modal = RecruitmentModal(SimpleNamespace(), 10, p.game, p)
    assert modal.notes_input.default == p.notes
    assert modal.notes_input.max_length >= len(p.notes)
