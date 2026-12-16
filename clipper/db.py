"""SQLite log of VODs, planned clips, uploads and views.
On GitHub Actions this file is committed back to the repo after each run,
so the next run knows what was already posted."""
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS vods (url TEXT PRIMARY KEY, campaign TEXT, done INTEGER DEFAULT 0,
                                 attempts INTEGER DEFAULT 0, error TEXT,
                                 added TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS clips (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  campaign TEXT, vod_url TEXT, start REAL, end REAL, score REAL,
  title TEXT, description TEXT, tags TEXT,
  video_id TEXT, posted_at TEXT, fails INTEGER DEFAULT 0, error TEXT,
  views INTEGER DEFAULT 0, likes INTEGER DEFAULT 0, comments INTEGER DEFAULT 0, privacy TEXT,
  created TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS stories (slug TEXT PRIMARY KEY, title TEXT, channel TEXT, video_id TEXT,
                                    publish_at TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
"""

# columns added after the first release (added automatically to old databases)
MIGRATIONS = {
    "clips": {"channel": "TEXT", "credit": "TEXT", "hook": "TEXT", "hook_tpl": "TEXT", "publish_at": "TEXT",
              "drive_id": "TEXT", "ig_media_id": "TEXT", "ig_permalink": "TEXT", "ig_posted_at": "TEXT",
              "ig_views": "INTEGER DEFAULT 0", "ig_likes": "INTEGER DEFAULT 0", "ig_fails": "INTEGER DEFAULT 0",
              "ig_error": "TEXT", "ig_only": "INTEGER DEFAULT 0", "ig_audio": "TEXT", "ig_at": "TEXT"},
}


def connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    for table, cols in MIGRATIONS.items():
        have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        for col, typ in cols.items():
            if col not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    con.commit()
    return con


def get_meta(con, key, default=None):
    r = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_meta(con, key, value):
    con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, str(value)))
    con.commit()
