"""Task queue and progress state in SQLite (WAL), shared by all collector processes.

Why SQLite and not DuckDB: several processes (one per lane: iss main, iss ticks, apim) claim and finish tasks
concurrently; DuckDB allows a single writing process per file, SQLite in WAL mode handles this.

A task = (dataset, key) with JSON params, a lane, a priority (lower runs first) and a status:
    pending -> running -> done | failed (after max attempts) ; 'running' left by a crash is reset on start.
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    dataset   TEXT NOT NULL,
    key       TEXT NOT NULL,
    lane      TEXT NOT NULL,
    priority  REAL NOT NULL DEFAULT 0,
    params    TEXT NOT NULL DEFAULT '{}',
    status    TEXT NOT NULL DEFAULT 'pending',
    attempts  INTEGER NOT NULL DEFAULT 0,
    rows      INTEGER,
    requests  INTEGER,
    error     TEXT,
    not_before TEXT,
    created   TEXT NOT NULL,
    updated   TEXT NOT NULL,
    PRIMARY KEY (dataset, key)
);
CREATE INDEX IF NOT EXISTS tasks_claim ON tasks (lane, status, priority);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT, updated TEXT);
"""


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


@dataclass
class Task:
    dataset: str
    key: str
    lane: str
    priority: float = 0.0
    params: dict | None = None
    attempts: int = 0

    @property
    def p(self) -> dict:
        return self.params or {}


class State:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(path, timeout=60, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(tasks)")}
        if "note" not in cols:                       # migration: notes of successful tasks (cursor quirks etc.)
            try:
                self.db.execute("ALTER TABLE tasks ADD COLUMN note TEXT")
            except sqlite3.OperationalError:          # another process added it concurrently
                pass

    def close(self) -> None:
        self.db.close()

    # -- planning -------------------------------------------------------------------------------------------------
    def add(self, tasks: list[Task], replace_pending: bool = False) -> int:
        """Insert tasks; existing (dataset, key) are kept (done stays done). replace_pending refreshes the params /
        priority of tasks that have not run yet. Returns the number of new tasks."""
        now = _now()
        before = self.count()
        verb = "INSERT OR IGNORE"
        with self.db:
            self.db.execute("BEGIN")
            self.db.executemany(
                f"{verb} INTO tasks (dataset, key, lane, priority, params, created, updated) VALUES (?,?,?,?,?,?,?)",
                [(t.dataset, t.key, t.lane, t.priority, json.dumps(t.params or {}, default=str), now, now)
                 for t in tasks])
            if replace_pending:
                self.db.executemany(
                    "UPDATE tasks SET priority=?, params=?, lane=?, updated=? "
                    "WHERE dataset=? AND key=? AND status='pending'",
                    [(t.priority, json.dumps(t.params or {}, default=str), t.lane, now, t.dataset, t.key)
                     for t in tasks])
        return self.count() - before

    def requeue(self, dataset: str, keys: list[str] | None = None, statuses=("done", "failed"),
                since: str | None = None, until: str | None = None) -> int:
        """Send tasks back to pending. keys: explicit list (chunked, any length); since/until: key range
        (keys are date-like for most datasets, e.g. 'shares/2026-09-24')."""
        base = f"UPDATE tasks SET status='pending', attempts=0, error=NULL, not_before=NULL, updated=? " \
               f"WHERE dataset=? AND status IN ({','.join('?' * len(statuses))})"
        args0: list = [_now(), dataset, *statuses]
        if since is not None:
            base += " AND key >= ?"
            args0.append(since)
        if until is not None:
            base += " AND key <= ?"
            args0.append(until)
        n = 0
        with self.db:
            self.db.execute("BEGIN")
            if keys is None:
                n = self.db.execute(base, args0).rowcount
            else:
                for i in range(0, len(keys), 500):          # SQLite variable limit
                    chunk = keys[i:i + 500]
                    n += self.db.execute(base + f" AND key IN ({','.join('?' * len(chunk))})",
                                         args0 + chunk).rowcount
        return n

    def requeue_with(self, tasks: list[Task], statuses=("done", "failed")) -> int:
        """Atomically put existing tasks back to pending WITH new params/priority/lane (one transaction, so a lane
        cannot claim a task between the status change and the params change)."""
        now = _now()
        n = 0
        with self.db:
            self.db.execute("BEGIN")
            for t in tasks:
                n += self.db.execute(
                    f"UPDATE tasks SET status='pending', attempts=0, error=NULL, not_before=NULL, priority=?, "
                    f"params=?, lane=?, updated=? WHERE dataset=? AND key=? AND status IN "
                    f"({','.join('?' * len(statuses))})",
                    [t.priority, json.dumps(t.params or {}, default=str), t.lane, now, t.dataset, t.key,
                     *statuses]).rowcount
        return n

    def release(self, t: "Task", retry_in_s: float, error: str = "") -> None:
        """Back to pending after `retry_in_s` WITHOUT spending an attempt (not published yet, token renewal...)."""
        nb = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=retry_in_s)).isoformat(timespec="seconds")
        with self.db:
            self.db.execute("UPDATE tasks SET status='pending', attempts=max(attempts-1, 0), error=?, not_before=?, "
                            "updated=? WHERE dataset=? AND key=?", (error[:2000] or None, nb, _now(), t.dataset,
                                                                    t.key))

    # -- running --------------------------------------------------------------------------------------------------
    def reset_running(self, lane: str) -> int:
        with self.db:
            return self.db.execute("UPDATE tasks SET status='pending', updated=? WHERE lane=? AND status='running'",
                                   (_now(), lane)).rowcount

    def claim(self, lane: str, datasets: list[str] | None = None) -> Task | None:
        now = _now()
        cond = "lane=? AND status='pending' AND (not_before IS NULL OR not_before<=?)"
        args: list = [lane, now]
        if datasets:
            cond += f" AND dataset IN ({','.join('?' * len(datasets))})"
            args += datasets
        with self.db:
            row = self.db.execute(
                f"UPDATE tasks SET status='running', attempts=attempts+1, updated=? WHERE rowid = "
                f"(SELECT rowid FROM tasks WHERE {cond} ORDER BY priority, key LIMIT 1) "
                f"RETURNING dataset, key, lane, priority, params, attempts", [now, *args]).fetchone()
        if not row:
            return None
        return Task(row[0], row[1], row[2], row[3], json.loads(row[4]), row[5])

    def done(self, t: Task, rows: int, requests: int, note: str | None = None) -> None:
        with self.db:
            self.db.execute("UPDATE tasks SET status='done', rows=?, requests=?, error=NULL, note=?, updated=? "
                            "WHERE dataset=? AND key=?", (rows, requests, (note or None) and note[:4000], _now(),
                                                         t.dataset, t.key))

    def fail(self, t: Task, error: str, retry_in_s: float | None, max_attempts: int = 6) -> None:
        final = retry_in_s is None or t.attempts >= max_attempts
        nb = None if final else (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=retry_in_s)).isoformat(
            timespec="seconds")
        with self.db:
            self.db.execute("UPDATE tasks SET status=?, error=?, not_before=?, updated=? WHERE dataset=? AND key=?",
                            ("failed" if final else "pending", error[:2000], nb, _now(), t.dataset, t.key))

    # -- reporting ------------------------------------------------------------------------------------------------
    def count(self, **where) -> int:
        q = "SELECT count(*) FROM tasks"
        if where:
            q += " WHERE " + " AND ".join(f"{k}=?" for k in where)
        return self.db.execute(q, list(where.values())).fetchone()[0]

    def summary(self) -> list[tuple]:
        return self.db.execute(
            "SELECT lane, dataset, status, count(*), coalesce(sum(rows),0), coalesce(sum(requests),0) "
            "FROM tasks GROUP BY lane, dataset, status ORDER BY lane, dataset, status").fetchall()

    def kv_get(self, k: str, default=None):
        row = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(row[0]) if row else default

    def kv_delete(self, k: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM kv WHERE k=?", (k,))

    def kv_set(self, k: str, v) -> None:
        with self.db:
            self.db.execute("INSERT INTO kv (k, v, updated) VALUES (?,?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v, "
                            "updated=excluded.updated", (k, json.dumps(v, default=str), _now()))
