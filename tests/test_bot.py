from types import SimpleNamespace
from unittest.mock import Mock

import discord
import pytest

from recruitment.bot import RecruitBot
from recruitment.config import Settings
from recruitment.domain import DomainError, Party
from recruitment.store import Store


async def test_bot_has_only_needed_intents_and_admin_setup_command(tmp_path):
    bot = RecruitBot(Settings("test", 1, 1), Store(tmp_path / "test.sqlite3"))
    bot.store.set_config("commands_version", 1)
    async with bot:
        await bot.setup_hook()
        assert bot.intents.guilds and bot.intents.voice_states
        assert bot.intents.guild_messages
        assert not bot.intents.message_content and not bot.intents.members
        commands = {c.name: c for c in bot.tree.get_commands(guild=discord.Object(id=1))}
        assert "모집설정" in commands
        assert commands["모집설정"].default_permissions.manage_guild
        assert "모집정리" in commands
        assert any(v.is_persistent() for v in bot.persistent_views)


async def test_setup_permission_is_checked_in_code_not_just_command_defaults(tmp_path):
    bot = RecruitBot(Settings("test", 1, 1), Store(tmp_path / "test.sqlite3"))
    interaction = SimpleNamespace(guild_id=1, guild=SimpleNamespace(),
                                  permissions=SimpleNamespace(manage_guild=False))
    with pytest.raises(DomainError):
        bot.require_manager(interaction)
    interaction.permissions.manage_guild = True
    interaction.guild_id = 2
    with pytest.raises(DomainError):
        bot.require_manager(interaction)


async def test_disconnect_suppresses_cleanup_until_resynchronized(tmp_path):
    bot = RecruitBot(Settings("test", 1, 1), Store(tmp_path / "test.sqlite3"))
    bot.synchronized, bot.voice_snapshot_ready = True, True
    await bot.on_disconnect()
    assert not bot.synchronized and not bot.voice_snapshot_ready
    assert not bot.api.ready


async def test_first_start_registers_commands_once_and_records_version(tmp_path):
    bot = RecruitBot(Settings("test", 1, 1), Store(tmp_path / "test.sqlite3"))

    async def sync(*, guild):
        assert guild.id == 1
        return []

    bot.tree.sync = sync
    async with bot:
        await bot.setup_hook()
        assert bot.store.get_config("commands_version") == 1


async def test_stale_ready_flag_cannot_resynchronize_after_disconnect(tmp_path, monkeypatch):
    bot = RecruitBot(Settings("test", 1, 1), Store(tmp_path / "test.sqlite3"))
    monkeypatch.setattr(bot, "is_ready", lambda: True)
    monkeypatch.setattr(bot, "get_guild", lambda _: SimpleNamespace(unavailable=False))
    await bot.on_disconnect()
    await bot.synchronize()
    assert not bot.synchronized


async def test_guild_unavailable_never_reenables_snapshot(tmp_path, monkeypatch):
    bot = RecruitBot(Settings("test", 1, 1), Store(tmp_path / "test.sqlite3"))
    monkeypatch.setattr(bot, "is_ready", lambda: True)
    monkeypatch.setattr(bot, "get_guild", lambda _: SimpleNamespace(unavailable=True))
    await bot.on_guild_unavailable(SimpleNamespace(id=1))
    await bot.synchronize()
    assert not bot.synchronized and not bot.voice_snapshot_ready


async def test_cancelled_checkpoint_waits_for_writer_thread(tmp_path, monkeypatch):
    import asyncio
    import threading
    import time

    import state_sync

    bot = RecruitBot(Settings("test", 1, 1), Store(tmp_path / "test.sqlite3"))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(state_sync, "environment_key", lambda: b"unused-in-fake-transport")
    entered, release = threading.Event(), threading.Event()
    running = 0
    maximum = 0

    def write(*args):
        nonlocal running, maximum
        running += 1
        maximum = max(maximum, running)
        entered.set()
        release.wait(2)
        time.sleep(0.02)
        running -= 1

    monkeypatch.setattr(state_sync, "save", write)
    first = asyncio.create_task(bot.checkpoint())
    await asyncio.to_thread(entered.wait, 1)
    first.cancel()
    second = asyncio.create_task(bot.checkpoint())
    await asyncio.sleep(0.05)
    release.set()
    await asyncio.gather(first, second, return_exceptions=True)
    assert maximum == 1


async def test_raw_card_delete_closes_party_but_unrelated_guild_does_not(tmp_path):
    bot = RecruitBot(Settings("test", 1, 1), Store(tmp_path / "test.sqlite3"))
    p = Party(id="p1", guild_id=1, owner_id=10, game="롤", notes="", capacity=4,
              start_at=1796360400, created_at=1796356800, text_id=50, message_id=17, status="open")
    bot.store.save(p)

    async def delete_resource(p):
        return

    bot.service.api = SimpleNamespace(ready=True, delete_voice=delete_resource, delete_card=delete_resource)
    await bot.on_raw_message_delete(SimpleNamespace(guild_id=2, channel_id=50, message_id=17))
    assert bot.store.get(p.id).status == "open"
    await bot.on_raw_message_delete(SimpleNamespace(guild_id=1, channel_id=50, message_id=17))
    assert bot.store.get(p.id).status == "closed"


async def test_bulk_card_delete_ignores_unrelated_messages(tmp_path):
    bot = RecruitBot(Settings("test", 1, 1), Store(tmp_path / "test.sqlite3"))
    p = Party(id="p1", guild_id=1, owner_id=10, game="롤", notes="", capacity=4,
              start_at=1796360400, created_at=1796356800, text_id=50, message_id=17, status="open")
    bot.store.save(p)

    async def delete_resource(p):
        return

    bot.service.api = SimpleNamespace(ready=True, delete_voice=delete_resource, delete_card=delete_resource)
    await bot.on_raw_bulk_message_delete(SimpleNamespace(guild_id=1, channel_id=50, message_ids={17, 999}))
    assert bot.store.get(p.id).status == "closed"


async def test_presentation_upgrade_marks_existing_cards_for_one_refresh(tmp_path, monkeypatch):
    bot = RecruitBot(Settings("test", 1, 1), Store(tmp_path / "test.sqlite3"))
    p = Party(id="p1", guild_id=1, owner_id=10, game="롤", notes="", capacity=None,
              start_at=1796360400, created_at=1796356800, text_id=50, message_id=17, status="open")
    bot.store.save(p)
    bot.store.set_config("setup", {"text_id": 50, "category_id": 60})
    bot.store.set_config("ui_revision", 3)
    channel = Mock(spec=discord.TextChannel)

    async def send(**kwargs):
        return SimpleNamespace(id=18)

    async def checkpoint():
        pass

    channel.send = send
    monkeypatch.setattr(bot, "live_gateway", lambda: True)
    monkeypatch.setattr(bot, "get_guild", lambda _: SimpleNamespace(get_channel=lambda _: channel))
    monkeypatch.setattr(bot, "checkpoint", checkpoint)
    await bot.refresh_lobby()
    assert bot.store.get(p.id).card_dirty
    assert bot.store.get_config("ui_revision") == 4
