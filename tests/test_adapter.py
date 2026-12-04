from types import SimpleNamespace
from unittest.mock import Mock

import discord
import pytest

from recruitment.adapter import DiscordAdapter
from recruitment.domain import DomainError, Party


class Transport:
    def __init__(self):
        self.channels = {}
        self.messages = {}
        self.created = 0
        self.invalidate_fetch = False
        self.bot = SimpleNamespace(settings=SimpleNamespace(guild_id=1), user=SimpleNamespace(id=999),
                                   synchronized=True, voice_snapshot_ready=True, gateway_epoch=1,
                                   is_ready=lambda: True)
        self.bot.live_gateway = lambda: True
        self.bot.get_guild = lambda _: self

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    async def fetch_channels(self):
        if self.invalidate_fetch:
            self.bot.gateway_epoch += 1
        return list(self.channels.values())

    async def fetch_channel(self, channel_id):
        if channel_id not in self.channels:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"),
                                   {"code": 10003, "message": "Unknown Channel"})
        return self.channels[channel_id]

    def voice(self, channel_id, name, members=None):
        channel = Mock(spec=discord.VoiceChannel)
        channel.id, channel.name, channel.category_id = channel_id, name, 60
        channel.voice_states = {u: object() for u in (members or [])}

        async def delete(**kwargs):
            self.channels.pop(channel_id, None)

        channel.delete = delete
        self.channels[channel_id] = channel
        return channel

    def text(self):
        channel = Mock(spec=discord.TextChannel)
        channel.id = 50

        async def history(**kwargs):
            for message in list(self.messages.values()):
                yield message

        channel.history = history
        self.channels[50] = channel
        return channel

    def message(self, message_id, party_id, author_id=999):
        embed = discord.Embed().set_footer(text=f"모집 ID: {party_id}")

        async def delete():
            self.messages.pop(message_id, None)

        message = SimpleNamespace(id=message_id, author=SimpleNamespace(id=author_id),
                                  embeds=[embed], delete=delete)
        self.messages[message_id] = message
        return message


@pytest.fixture
def context():
    transport = Transport()
    p = Party(id="a" * 32, guild_id=1, owner_id=10, game="배그", notes="", capacity=4,
              created_at=1796356800, start_at=1796360400, text_id=50, category_id=60,
              voice_id=100, status="closing", close_reason="empty")
    return DiscordAdapter(transport.bot), transport, p


async def test_cleanup_recovers_lost_id_and_removes_only_tagged_rooms(context):
    api, transport, p = context
    p.voice_id = 0
    transport.voice(100, f"배그-{p.id}")
    transport.voice(101, f"배그-{p.id}")
    transport.voice(102, "ordinary-room")
    await api.delete_voice(p)
    assert set(transport.channels) == {102}


async def test_duplicate_tagged_room_with_members_prevents_auto_deletion(context):
    api, transport, p = context
    transport.voice(100, f"배그-{p.id}")
    transport.voice(101, f"배그-{p.id}", [20])
    with pytest.raises(DomainError):
        await api.delete_voice(p)
    assert set(transport.channels) == {100, 101}


async def test_gateway_epoch_change_during_rest_prevents_deletion(context):
    api, transport, p = context
    transport.voice(100, f"배그-{p.id}")
    transport.invalidate_fetch = True
    with pytest.raises(DomainError):
        await api.delete_voice(p)
    assert set(transport.channels) == {100}


async def test_deleted_text_channel_is_confirmed_absent_and_cleanup_succeeds(context):
    api, transport, p = context
    await api.delete_card(p)
    assert transport.messages == {}


async def test_lost_message_id_and_duplicate_posts_are_reconciled_on_cleanup(context):
    api, transport, p = context
    p.message_id = 0
    transport.text()
    transport.message(200, p.id)
    transport.message(201, p.id)
    transport.message(202, "different-party")
    transport.message(203, p.id, author_id=10)
    await api.delete_card(p)
    assert set(transport.messages) == {202, 203}


def test_voice_member_snapshot_counts_all_reconciled_rooms(context):
    api, transport, p = context
    p.extra_voice_ids = [101]
    transport.voice(100, f"배그-{p.id}", [10])
    transport.voice(101, f"배그-{p.id}", [20, 30])
    assert set(api.voice_members(p)) == {10, 20, 30}
    transport.bot.live_gateway = lambda: False
    assert api.voice_members(p) is None
