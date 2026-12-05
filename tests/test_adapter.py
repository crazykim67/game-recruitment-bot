from types import MethodType, SimpleNamespace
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
        self.bot.get_channel = self.get_channel
        self.bot.fetch_channel = self.fetch_channel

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

        async def edit(**kwargs):
            channel.name = kwargs["name"]
            return channel

        channel.edit = edit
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
    p.extra_voice_ids = [101]
    transport.voice(100, f"배그-{p.id}")
    transport.voice(101, f"배그-{p.id}", [20])
    with pytest.raises(DomainError):
        await api.delete_voice(p)
    assert set(transport.channels) == {100, 101}


async def test_uncheckpointed_legacy_duplicate_with_members_is_not_deleted(context):
    api, transport, p = context
    p.voice_id = 0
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


def test_room_name_is_readable_and_does_not_show_internal_id(context):
    api, transport, p = context
    p.room_number = 3
    p.notes = "퇴근 후 한 판"
    assert api.voice_name(p) == "퇴근 후 한 판"
    assert p.id not in api.voice_name(p)


async def test_existing_hash_named_room_is_renamed_without_changing_id(context):
    api, transport, p = context
    room = transport.voice(100, f"배그-{p.id}", [10])
    await api.rename_voice(p)
    assert room.name == "배그"
    assert room.id == 100 and set(room.voice_states) == {10}


async def test_user_renamed_room_is_not_overwritten(context):
    api, transport, p = context
    room = transport.voice(100, "우리끼리 게임방")
    await api.rename_voice(p)
    assert room.name == "우리끼리 게임방"


def test_same_game_rooms_are_recovered_by_unique_room_number(context):
    api, transport, p = context
    p.voice_id, p.room_number = 0, 3
    p.voice_provisioning = True
    transport.voice(100, api.creation_voice_name(p))
    transport.voice(101, "파티 준비 중 · bbbbbbbbbbbb")
    assert [c.id for c in api.matching_voices(p, list(transport.channels.values()))] == [100]


def test_recovery_recognizes_new_style_card_without_visible_identifier(context):
    from recruitment.ui import build_card

    api, transport, p = context
    message = SimpleNamespace(author=SimpleNamespace(id=999), embeds=[build_card(p)])
    assert api.is_our_card(message, p)


async def test_cancelling_unprovisioned_party_never_deletes_same_named_foreign_room(context):
    api, transport, p = context
    p.voice_id, p.room_number, p.close_reason = 0, 2, "manual"
    transport.voice(100, api.creation_voice_name(p), [20])
    await api.delete_voice(p)
    assert 100 in transport.channels


async def test_recovery_never_matches_channel_owned_by_another_party(context):
    from dataclasses import replace

    api, transport, p = context
    p.voice_id, p.room_number, p.voice_provisioning, p.close_reason = 0, 2, True, "manual"
    other = replace(p, id="b" * 32, voice_id=100)
    transport.bot.store = SimpleNamespace(active=lambda: [p, other])
    transport.voice(100, api.creation_voice_name(p), [20])
    await api.delete_voice(p)
    assert 100 in transport.channels


async def test_cache_miss_still_applies_updated_notes_name_via_rest(context):
    api, transport, p = context
    p.voice_label, p.notes = "이전 이름", "새 파티 이름"
    room = transport.voice(100, "이전 이름")
    del transport.channels[100]

    async def fetch(channel_id):
        return room

    transport.fetch_channel = fetch
    await api.rename_voice(p)
    assert room.name == "새 파티 이름" and p.voice_label == "새 파티 이름"


async def test_delete_dm_removes_only_a_message_authored_by_this_bot(context):
    api, transport, p = context
    channel = Mock(spec=discord.DMChannel)
    sent = {501: SimpleNamespace(id=501, author=SimpleNamespace(id=999))}

    async def delete():
        del sent[501]

    sent[501].delete = delete

    async def fetch(message_id):
        return sent[message_id]

    channel.fetch_message = fetch
    transport.channels[200010] = channel
    await api.delete_dm(200010, 501)
    assert sent == {}


async def test_delete_dm_refuses_to_delete_the_users_message(context):
    api, transport, p = context
    channel = Mock(spec=discord.DMChannel)
    sent = {501: SimpleNamespace(id=501, author=SimpleNamespace(id=10))}

    async def delete():
        del sent[501]

    sent[501].delete = delete

    async def fetch(message_id):
        return sent[message_id]

    channel.fetch_message = fetch
    transport.channels[200010] = channel
    with pytest.raises(DomainError):
        await api.delete_dm(200010, 501)
    assert 501 in sent


async def test_already_absent_dm_is_treated_as_success(context):
    api, transport, p = context
    await api.delete_dm(999999, 501)


async def test_dm_delete_refuses_guild_channel(context):
    api, transport, p = context
    transport.text()
    with pytest.raises(DomainError):
        await api.delete_dm(50, 501)


async def test_card_identity_mismatch_is_not_reported_as_deletion(context):
    api, transport, p = context
    channel = transport.text()
    message = transport.message(200, p.id, author_id=10)
    p.message_id = 200

    async def fetch(message_id):
        return message

    channel.fetch_message = fetch
    with pytest.raises(DomainError):
        await api.card_exists(p)


async def test_refresh_of_deleted_known_card_signals_closure_instead_of_recreation(context):
    import recruitment.service as service_module

    api, transport, p = context
    p.message_id = 200
    channel = transport.text()

    async def fetch(message_id):
        raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"),
                               {"code": 10008, "message": "Unknown Message"})

    channel.fetch_message = fetch
    with pytest.raises(service_module.CardDeleted):
        await api.refresh_card(p)
    assert p.message_id == 200 and transport.messages == {}


def with_unknown_channel_type(transport, voice_names):
    # Exercise the installed library's real parser, which aborts the whole list
    # on a Server Home or another channel type it does not yet understand.
    payloads = [{"id": "900", "type": 20, "name": "server-home"}]
    payloads.extend({"id": str(channel_id), "type": 2, "name": name,
                     "position": 0, "parent_id": "60", "bitrate": 64000,
                     "user_limit": 0, "permission_overwrites": []}
                    for channel_id, name in voice_names.items())
    deleted = []

    async def get_all(guild_id):
        return payloads

    async def delete_channel(channel_id, **kwargs):
        deleted.append(channel_id)

    transport.id = 1
    transport._voice_states = {}
    transport._state = SimpleNamespace(http=SimpleNamespace(get_all_guild_channels=get_all,
                                                            delete_channel=delete_channel))
    transport.bot.http = transport._state.http
    transport.fetch_channels = MethodType(discord.Guild.fetch_channels, transport)
    return deleted


async def test_unknown_server_channel_type_cannot_block_recruitment_cleanup(context):
    api, transport, p = context
    p.close_reason, p.extra_voice_ids = "manual", [101]
    deleted = with_unknown_channel_type(transport, {100: "party", 101: "party", 102: "unrelated"})
    await api.delete_voice(p)
    assert deleted == [100, 101]


async def test_unknown_channel_type_does_not_hide_recoverable_voice_posts(context):
    api, transport, p = context
    p.voice_id, p.room_number, p.voice_provisioning = 0, 10, True
    category = Mock(spec=discord.CategoryChannel)
    transport.channels[60] = category
    deleted = with_unknown_channel_type(transport, {100: api.creation_voice_name(p),
                                                   101: api.creation_voice_name(p), 102: "unrelated"})
    assert await api.ensure_voice(p) == 100
    assert p.extra_voice_ids == [101]
    assert deleted == []


async def test_unknown_channel_fallback_still_refuses_cleanup_after_disconnect(context):
    api, transport, p = context
    p.close_reason = "manual"
    deleted = with_unknown_channel_type(transport, {100: "party"})
    get_all = transport._state.http.get_all_guild_channels

    async def disconnect_during_fetch(guild_id):
        transport.bot.gateway_epoch += 1
        return await get_all(guild_id)

    transport._state.http.get_all_guild_channels = disconnect_during_fetch
    with pytest.raises(DomainError):
        await api.delete_voice(p)
    assert deleted == []


async def test_new_voice_post_uses_final_name_and_never_adopts_same_named_user_room(context):
    api, transport, p = context
    p.voice_id, p.room_number, p.voice_provisioning = 0, 10, True
    p.voice_creation_name = "함께 놀아요"
    p.notes = p.voice_creation_name
    p.voice_create_started = 0
    category = Mock(spec=discord.CategoryChannel)
    transport.channels[60] = category
    transport.voice(101, p.voice_creation_name)
    events = []

    async def checkpoint(attempted=True):
        p.voice_create_started = 123 if attempted else 0
        events.append("checkpoint")

    async def create(name, **kwargs):
        assert events == ["checkpoint"]
        events.append(name)
        return transport.voice(100, name)

    transport.create_voice_channel = create
    assert await api.ensure_voice(p, before_create=checkpoint) == 100
    assert events == ["checkpoint", p.voice_creation_name]
    assert transport.channels[101].name == p.voice_creation_name


async def test_uncertain_named_create_recovers_only_exact_bot_audit_evidence(context):
    api, transport, p = context
    p.voice_id, p.room_number, p.voice_provisioning = 0, 10, True
    p.voice_creation_name, p.voice_create_started = "같은 이름", 1796356800
    transport.channels[60] = Mock(spec=discord.CategoryChannel)
    for channel_id in (100, 101, 102):
        transport.voice(channel_id, p.voice_creation_name)

    async def audit_logs(**kwargs):
        assert kwargs["action"] == discord.AuditLogAction.channel_create
        for channel_id, user_id, reason in [(101, 10, f"게임 모집 {p.id}"),
                                             (102, 999, "게임 모집 other"),
                                             (100, 999, f"게임 모집 {p.id}")]:
            yield SimpleNamespace(target=SimpleNamespace(id=channel_id), user=SimpleNamespace(id=user_id),
                                  reason=reason)

    transport.audit_logs = audit_logs
    assert await api.ensure_voice(p) == 100
    p.close_reason = "manual"
    await api.delete_voice(p)
    assert set(transport.channels) == {60, 101, 102}


async def test_uncertain_named_create_without_evidence_does_not_duplicate_or_delete_foreign_room(context):
    api, transport, p = context
    p.voice_id, p.room_number, p.voice_provisioning = 0, 10, True
    p.voice_creation_name, p.voice_create_started = "같은 이름", 1796356800
    transport.channels[60] = Mock(spec=discord.CategoryChannel)
    transport.voice(101, p.voice_creation_name)

    async def audit_logs(**kwargs):
        raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")
        yield

    transport.audit_logs = audit_logs
    with pytest.raises(DomainError):
        await api.ensure_voice(p)
    with pytest.raises(DomainError):
        await api.delete_voice(p)
    assert set(transport.channels) == {60, 101}


async def test_named_create_rejection_keeps_intent_because_library_may_have_retried_an_accepted_post(context):
    api, transport, p = context
    p.voice_id, p.room_number, p.voice_provisioning = 0, 10, True
    p.voice_creation_name = "한 판"
    transport.channels[60] = Mock(spec=discord.CategoryChannel)

    async def checkpoint(attempted=True):
        p.voice_create_started = 123 if attempted else 0

    async def create(*args, **kwargs):
        raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")

    transport.create_voice_channel = create
    with pytest.raises(discord.Forbidden):
        await api.ensure_voice(p, before_create=checkpoint)
    assert p.voice_create_started == 123


async def test_audit_proven_room_already_deleted_does_not_block_party_cleanup(context):
    api, transport, p = context
    p.voice_id, p.room_number, p.voice_provisioning = 0, 10, True
    p.voice_creation_name, p.voice_create_started = "한 판", 123

    async def audit_logs(**kwargs):
        yield SimpleNamespace(target=SimpleNamespace(id=100), user=SimpleNamespace(id=999),
                              reason=f"게임 모집 {p.id}")

    transport.audit_logs = audit_logs
    await api.delete_voice(p)


@pytest.mark.parametrize("failure", ["disconnect", "checkpoint"])
async def test_named_create_preflight_failure_resets_intent_that_was_never_posted(context, failure):
    api, transport, p = context
    p.voice_id, p.room_number, p.voice_provisioning = 0, 10, True
    p.voice_creation_name = "한 판"
    transport.channels[60] = Mock(spec=discord.CategoryChannel)
    checkpoints = []

    async def checkpoint(attempted=True):
        p.voice_create_started = 123 if attempted else 0
        checkpoints.append(attempted)
        if attempted:
            if failure == "checkpoint":
                raise OSError("checkpoint failed")
            transport.bot.gateway_epoch += 1

    with pytest.raises((DomainError, OSError)):
        await api.ensure_voice(p, before_create=checkpoint)
    assert p.voice_create_started == 0
    assert checkpoints == [True, False]
