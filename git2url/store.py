"""SQLite: the apps, their deployments and the logs. Also the job queue."""

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS apps (
    name TEXT PRIMARY KEY,
    repo_url TEXT NOT NULL,
    branch TEXT,
    webhook_secret TEXT NOT NULL,
    live_id INTEGER            -- the deployment that serves traffic now
);
CREATE TABLE IF NOT EXISTS deployments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app TEXT NOT NULL REFERENCES apps ON DELETE CASCADE,
    cause TEXT NOT NULL,       -- create | manual | push | rollback | settings
    status TEXT NOT NULL,      -- queued | running | live | replaced | failed | skipped
    commit_sha TEXT,
    image TEXT,
    error TEXT,
    steps TEXT NOT NULL DEFAULT '{}',   -- {"clone": 1.2, "build": 30.1}
    created_at REAL NOT NULL,
    finished_at REAL
);
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deployment_id INTEGER NOT NULL REFERENCES deployments ON DELETE CASCADE,
    step TEXT NOT NULL,
    line TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS logs_by_deployment ON logs (deployment_id, id);
"""

MAX_LINE = 2000


class Store:
    def __init__(self, path: Path | str):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(SCHEMA)

    def query(self, sql: str, *args) -> list[dict]:
        with self.lock:
            return [dict(row) for row in self.db.execute(sql, args)]

    def one(self, sql: str, *args) -> dict | None:
        rows = self.query(sql, *args)
        return rows[0] if rows else None

    # --- apps ---

    def add_app(self, name: str, repo_url: str, branch: str | None, secret: str) -> bool:
        """False if the name is taken."""
        try:
            self.query(
                "INSERT INTO apps (name, repo_url, branch, webhook_secret) VALUES (?, ?, ?, ?)",
                name, repo_url, branch, secret,
            )  # fmt: skip
        except sqlite3.IntegrityError:
            return False
        return True

    def app(self, name: str) -> dict | None:
        return self.one("SELECT * FROM apps WHERE name = ?", name)

    def apps(self) -> list[dict]:
        return self.query("SELECT * FROM apps ORDER BY name")

    def delete_app(self, name: str) -> bool:
        """False if a deployment is running, because it would recreate what we delete."""
        with self.lock:
            if self.one("SELECT 1 FROM deployments WHERE app = ? AND status = 'running'", name):
                return False
            self.query("DELETE FROM apps WHERE name = ?", name)
            return True

    # --- deployments ---

    def enqueue(self, app: str, cause: str, reuse: dict | None = None) -> int:
        """Add a job. With reuse, run that deployment's image again and skip the build."""
        with self.lock:
            return self.db.execute(
                "INSERT INTO deployments (app, cause, status, commit_sha, image, created_at)"
                " VALUES (?, ?, 'queued', ?, ?, ?)",
                (app, cause, reuse and reuse["commit_sha"], reuse and reuse["image"], time.time()),
            ).lastrowid

    def claim(self) -> dict | None:
        """Take the next job, or None.

        One app never has two running at once. If several are waiting for the
        same app, only the newest runs: deploying older ones first is wasted work.
        """
        with self.lock:
            job = self.one(
                "SELECT max(id) AS id, app FROM deployments d WHERE status = 'queued'"
                " AND NOT EXISTS (SELECT 1 FROM deployments r"
                "                 WHERE r.app = d.app AND r.status = 'running')"
                " GROUP BY app ORDER BY min(id) LIMIT 1"
            )
            if job is None:
                return None
            self.query(
                "UPDATE deployments SET status = 'skipped', finished_at = ?,"
                " error = 'A newer deployment replaced this one'"
                " WHERE app = ? AND status = 'queued' AND id < ?",
                time.time(), job["app"], job["id"],
            )  # fmt: skip
            self.query("UPDATE deployments SET status = 'running' WHERE id = ?", job["id"])
            return self.deployment(job["id"])

    def deployment(self, deployment_id: int) -> dict | None:
        row = self.one("SELECT * FROM deployments WHERE id = ?", deployment_id)
        return row and {**row, "steps": json.loads(row["steps"])}

    def deployments(self, app: str, limit: int = 20) -> list[dict]:
        rows = self.query(
            "SELECT * FROM deployments WHERE app = ? ORDER BY id DESC LIMIT ?", app, limit
        )
        return [{**row, "steps": json.loads(row["steps"])} for row in rows]

    def update(self, deployment_id: int, **values) -> None:
        columns = ", ".join(f"{name} = ?" for name in values)  # names come from our own code
        self.query(
            f"UPDATE deployments SET {columns} WHERE id = ?",  # noqa: S608
            *values.values(), deployment_id,
        )  # fmt: skip

    def go_live(self, job: dict) -> None:
        with self.lock:
            self.query(
                "UPDATE deployments SET status = 'replaced' WHERE app = ? AND status = 'live'",
                job["app"],
            )
            self.update(job["id"], status="live", finished_at=time.time())
            self.query("UPDATE apps SET live_id = ? WHERE name = ?", job["id"], job["app"])

    def fail(self, deployment_id: int, error: str) -> None:
        self.update(deployment_id, status="failed", error=error, finished_at=time.time())

    def recover(self) -> int:
        """After a crash, jobs marked running have no worker. Queued ones just continue."""
        with self.lock:
            stuck = self.query("SELECT id FROM deployments WHERE status = 'running'")
            for row in stuck:
                self.fail(row["id"], "git2url restarted during this deployment")
            return len(stuck)

    # --- logs ---

    def log(self, deployment_id: int, step: str, line: str) -> None:
        self.query(
            "INSERT INTO logs (deployment_id, step, line) VALUES (?, ?, ?)",
            deployment_id, step, line[:MAX_LINE],
        )  # fmt: skip

    def logs(self, deployment_id: int, after: int = 0) -> list[dict]:
        return self.query(
            "SELECT id, step, line FROM logs WHERE deployment_id = ? AND id > ?"
            " ORDER BY id LIMIT 1000",
            deployment_id, after,
        )  # fmt: skip
