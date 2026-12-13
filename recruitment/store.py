import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .domain import Party

SCHEMA_VERSION = "1"


def validate_database(path, *, recover=False):
    # Recovery is opt-in under the host lock. mode=rw still refuses to create
    # a missing database, while allowing SQLite to roll back a hot journal.
    mode = "rw" if recover else "ro"
    with closing(sqlite3.connect(f"{Path(path).as_uri()}?mode={mode}", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("상태 DB가 손상되었습니다. 초기화하지 않고 중단합니다.")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"parties", "deliveries", "config", "meta"} <= tables:
            raise ValueError("모집 상태 DB의 스키마가 아닙니다.")
        if db.execute("SELECT value FROM meta WHERE key='schema'").fetchone() != (SCHEMA_VERSION,):
            raise ValueError("지원하지 않는 DB 버전입니다.")


class Store:
    def __init__(self, path):
        self.path = Path(path).resolve()
        if self.path.exists():
            validate_database(self.path)
            self.init_dm_records()
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO meta VALUES('schema', '1');
                CREATE TABLE parties(id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE deliveries(party_id TEXT, stage TEXT, user_id INTEGER,
                    status TEXT NOT NULL, updated REAL NOT NULL,
                    PRIMARY KEY(party_id, stage, user_id));
                CREATE TABLE config(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)
        self.init_dm_records()

    def init_dm_records(self):
        # Additive migration: legacy v1 party/delivery records stay intact.
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS dm_messages(
                message_id TEXT PRIMARY KEY, channel_id TEXT NOT NULL,
                party_id TEXT NOT NULL, user_id INTEGER NOT NULL, stage TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'sent', retry_at REAL NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0)""")
            db.execute("CREATE INDEX IF NOT EXISTS dm_cleanup_due ON dm_messages(state,retry_at)")

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=20)) as db:
            with db:
                yield db

    def save(self, party: Party):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO parties VALUES(?,?)",
                       (party.id, json.dumps(party.to_dict(), ensure_ascii=False)))

    def get(self, party_id: str) -> Party | None:
        with self.connect() as db:
            row = db.execute("SELECT data FROM parties WHERE id=?", (party_id,)).fetchone()
        return Party.from_dict(json.loads(row[0])) if row else None

    def active(self) -> list[Party]:
        with self.connect() as db:
            rows = db.execute("SELECT data FROM parties ORDER BY rowid").fetchall()
        return [p for r in rows if (p := Party.from_dict(json.loads(r[0]))).status != "closed"]

    def set_config(self, key, value):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO config VALUES(?,?)", (key, json.dumps(value)))

    def get_config(self, key, default=None):
        with self.connect() as db:
            row = db.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def allocate_room_number(self):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM config WHERE key='room_sequence'").fetchone()
            number = int(json.loads(row[0])) + 1 if row else 1
            db.execute("INSERT OR REPLACE INTO config VALUES('room_sequence',?)", (json.dumps(number),))
        return number

    def claim_delivery(self, party_id, stage, user_id, now):
        with self.connect() as db:
            # A crashed, remotely persisted 'claimed' row is deliberately not resent.
            cur = db.execute("INSERT OR IGNORE INTO deliveries VALUES(?,?,?,?,?)",
                             (party_id, stage, user_id, "claimed", now))
            if cur.rowcount:
                return True
            cur = db.execute("UPDATE deliveries SET status='claimed',updated=? WHERE party_id=? AND stage=? "
                             "AND user_id=? AND status='retry' AND updated<=?",
                             (now, party_id, stage, user_id, now - 30))
            return bool(cur.rowcount)

    def finish_delivery(self, party_id, stage, user_id, status, now=0, *, receipt=None):
        with self.connect() as db:
            if status == "sent" and receipt is not None:
                channel_id, message_id = receipt
                db.execute("INSERT OR IGNORE INTO dm_messages(message_id,channel_id,party_id,user_id,stage) "
                           "VALUES(?,?,?,?,?)", (str(message_id), str(channel_id), party_id, user_id, stage))
            db.execute("UPDATE deliveries SET status=?,updated=? WHERE party_id=? AND stage=? AND user_id=?",
                       (status, now, party_id, stage, user_id))

    def delivery_status(self, party_id, stage, user_id):
        with self.connect() as db:
            row = db.execute("SELECT status FROM deliveries WHERE party_id=? AND stage=? AND user_id=?",
                             (party_id, stage, user_id)).fetchone()
        return row[0] if row else None

    def queue_dm_cleanup(self, party_id):
        with self.connect() as db:
            db.execute("UPDATE dm_messages SET state='pending',retry_at=0 WHERE party_id=? AND state='sent'",
                       (party_id,))

    def pending_dm_cleanup(self, now, limit=10):
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT message_id,channel_id,party_id FROM dm_messages "
                              "WHERE state='pending' AND retry_at<=? ORDER BY retry_at,message_id LIMIT ?",
                              (now, limit)).fetchall()
        return [{"message_id": int(r["message_id"]), "channel_id": int(r["channel_id"]),
                 "party_id": r["party_id"]} for r in rows]

    def finish_dm_cleanup(self, message_id):
        with self.connect() as db:
            db.execute("UPDATE dm_messages SET state='deleted' WHERE message_id=?", (str(message_id),))

    def defer_dm_cleanup(self, message_id, now):
        with self.connect() as db:
            row = db.execute("SELECT attempts FROM dm_messages WHERE message_id=?", (str(message_id),)).fetchone()
            if row:
                delay = min(3600, 30 * 2 ** min(row[0], 7))
                db.execute("UPDATE dm_messages SET attempts=attempts+1,retry_at=? WHERE message_id=?",
                           (now + delay, str(message_id)))

    def prune(self, before):
        with self.connect() as db:
            for row in db.execute("SELECT id,data FROM parties").fetchall():
                p = Party.from_dict(json.loads(row[1]))
                if p.status == "closed" and p.start_at < before:
                    if db.execute("SELECT 1 FROM dm_messages WHERE party_id=? AND state='pending' LIMIT 1",
                                  (p.id,)).fetchone():
                        continue
                    db.execute("DELETE FROM deliveries WHERE party_id=?", (p.id,))
                    db.execute("DELETE FROM dm_messages WHERE party_id=?", (p.id,))
                    db.execute("DELETE FROM parties WHERE id=?", (p.id,))
