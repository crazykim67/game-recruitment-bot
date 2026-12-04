from datetime import datetime, timezone

import pytest

from recruitment.domain import DomainError, Party, edit, join, leave, parse_start, wait
from recruitment.store import Store

NOW = 1796356800  # 2026-12-04 04:00 UTC


def party(**kw):
    return Party(id="p1", guild_id=1, owner_id=10, game="배그", notes="일반", capacity=2,
                 start_at=NOW + 7200, created_at=NOW, participants=[10], **kw)


def test_korean_time_is_converted_to_utc():
    assert parse_start("2026-12-05", "21:00", NOW) == datetime(2026, 12, 5, 12, tzinfo=timezone.utc).timestamp()


@pytest.mark.parametrize("day,clock", [("2026-02-30", "21:00"), ("2026-12-05", "24:00"),
                                       ("2026-12-01", "21:00"), ("12/05", "21:00")])
def test_invalid_or_past_time_is_rejected(day, clock):
    with pytest.raises(DomainError):
        parse_start(day, clock, NOW)


def test_capacity_and_duplicate_clicks_and_wait_order():
    p = party()
    join(p, 20, NOW)
    join(p, 20, NOW)
    join(p, 30, NOW)
    wait(p, 40)
    assert p.participants == [10, 20]
    assert p.waiting == [30, 40]
    leave(p, 20, NOW)
    assert p.participants == [10, 30]
    assert p.waiting == [40]
    assert p.joined_at[30] == NOW


def test_owner_cannot_leave_without_closing():
    with pytest.raises(DomainError):
        leave(party(), 10, NOW)


def test_waiting_again_does_not_reorder_and_participant_cannot_wait():
    p = party()
    wait(p, 20)
    wait(p, 30)
    wait(p, 20)
    assert p.waiting == [20, 30]
    with pytest.raises(DomainError):
        wait(p, 10)


def test_edit_is_owner_only_and_does_not_eject_members():
    p = party()
    join(p, 20, NOW)
    with pytest.raises(DomainError):
        edit(p, 20, "new", 2, NOW + 8000, NOW)
    with pytest.raises(DomainError):
        edit(p, 10, "new", 1, NOW + 8000, NOW)
    edit(p, 10, "new", 4, NOW + 8000, NOW)
    assert (p.notes, p.capacity, p.start_at) == ("new", 4, NOW + 8000)


def test_store_roundtrip_and_delivery_claim(tmp_path):
    path = tmp_path / "state.sqlite3"
    store = Store(path)
    p = party()
    p.joined_at[10] = NOW
    store.save(p)
    assert store.claim_delivery("p1", "start", 10, NOW) is True
    assert store.claim_delivery("p1", "start", 10, NOW) is False
    store.finish_delivery("p1", "start", 10, "sent")
    restored = Store(path)
    assert restored.get("p1") == p
    assert restored.delivery_status("p1", "start", 10) == "sent"
    assert restored.get("missing") is None


def test_store_rejects_corrupt_file_instead_of_reset(tmp_path):
    path = tmp_path / "state.sqlite3"
    path.write_bytes(b"not a sqlite database")
    with pytest.raises(Exception):
        Store(path)


def test_unrelated_cancel_does_not_promote_voluntary_waiters():
    p = party()
    wait(p, 20)
    leave(p, 999, NOW)
    assert p.participants == [10]
    assert p.waiting == [20]


def test_legacy_store_gets_dm_table_without_losing_delivery_history(tmp_path):
    path = tmp_path / "old.sqlite3"
    store = Store(path)
    store.save(party())
    store.claim_delivery("p1", "before", 10, NOW)
    store.finish_delivery("p1", "before", 10, "sent")
    with store.connect() as db:
        db.execute("DROP TABLE IF EXISTS dm_messages")
    migrated = Store(path)
    assert migrated.get("p1") is not None
    assert migrated.delivery_status("p1", "before", 10) == "sent"
    with migrated.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM dm_messages").fetchone()[0] == 0


def test_sent_dm_receipt_and_pending_cleanup_survive_restart(tmp_path):
    path = tmp_path / "state.sqlite3"
    store = Store(path)
    store.save(party())
    store.claim_delivery("p1", "before", 10, NOW)
    store.finish_delivery("p1", "before", 10, "sent", NOW, receipt=(1234, 5678))
    store.queue_dm_cleanup("p1")
    reopened = Store(path)
    rows = reopened.pending_dm_cleanup(NOW)
    assert len(rows) == 1
    assert (rows[0]["channel_id"], rows[0]["message_id"]) == (1234, 5678)


def test_pruning_keeps_closed_party_while_dm_deletion_is_pending(tmp_path):
    store = Store(tmp_path / "state.sqlite3")
    p = party()
    p.status = "closed"
    store.save(p)
    store.claim_delivery(p.id, "before", 10, NOW)
    store.finish_delivery(p.id, "before", 10, "sent", NOW, receipt=(1234, 5678))
    store.queue_dm_cleanup(p.id)
    store.prune(NOW + 999999)
    assert store.get(p.id) is not None
    assert len(store.pending_dm_cleanup(NOW)) == 1
