"""SQLite хранит политики, этапы операций и временной ряд каждого режима отдельно."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from threading import RLock


def now():
    return datetime.now(timezone.utc)


def encode(value):
    return json.dumps(value, ensure_ascii=False, default=str)


class History:
    def __init__(self, path, mode):
        self.mode = mode
        self.lock = RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        with self.transaction() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS policies(mode TEXT PRIMARY KEY, config TEXT);
            CREATE TABLE IF NOT EXISTS operations(
              id TEXT PRIMARY KEY, mode TEXT, time TEXT, kind TEXT, status TEXT, body TEXT);
            CREATE INDEX IF NOT EXISTS recent ON operations(mode,time);
            CREATE TABLE IF NOT EXISTS samples(mode TEXT,time TEXT,body TEXT,PRIMARY KEY(mode,time));
            """)

    @contextmanager
    def transaction(self):
        # Одно соединение разделяют обработчики HTTP и фоновый контроллер.
        with self.lock, self.db:
            yield self.db

    def policies(self, value=None):
        with self.transaction() as db:
            if value is not None:
                db.execute(
                    "REPLACE INTO policies VALUES (?,?)", (self.mode, encode(value))
                )
            row = db.execute(
                "SELECT config FROM policies WHERE mode=?", (self.mode,)
            ).fetchone()
            return json.loads(row[0]) if row else {}

    def record(self, event):
        with self.transaction() as db:
            db.execute(
                "REPLACE INTO operations VALUES (?,?,?,?,?,?)",
                (
                    event["id"],
                    self.mode,
                    event["time"],
                    event["kind"],
                    event["status"],
                    encode(event),
                ),
            )

    def sample(self, data):
        with self.transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO samples VALUES (?,?,?)",
                (self.mode, data["time"], encode(data)),
            )
            db.execute(
                "DELETE FROM samples WHERE time<?",
                ((now() - timedelta(days=1)).isoformat(),),
            )
            db.execute(
                "DELETE FROM operations WHERE time<? AND status!='running'",
                ((now() - timedelta(days=30)).isoformat(),),
            )

    def query(self, minutes=None, kind="", status="", id="", metrics=False):
        sql = (
            "SELECT body FROM "
            + ("samples" if metrics else "operations")
            + " WHERE mode=?"
        )
        args = [self.mode]
        if minutes:
            sql += " AND time>=?"
            args.append((now() - timedelta(minutes=minutes)).isoformat())
        for key, value in (("kind", kind), ("status", status), ("id", id)):
            if value:
                sql += f" AND {key}=?"
                args.append(value)
        with self.transaction() as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    sql + (" ORDER BY time" if metrics else " ORDER BY time DESC"), args
                )
            ]
