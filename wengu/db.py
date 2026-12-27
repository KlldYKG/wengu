"""SQLite 连接、初始化与通用工具。

只使用 Python 标准库 sqlite3；默认每个调用方持有一个连接，写操作通过事务保证原子性。
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def utc_now() -> str:
    """UTC ISO 时间戳（秒级）。仅用于审计字段；业务日期一律由调用方显式传入。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today_iso() -> str:
    return date.today().isoformat()


def parse_iso_date(value: str | date, field_name: str = "日期") -> date:
    """把 'YYYY-MM-DD' 解析为 date；非法值给出明确中文错误。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise ValueError(f"{field_name} 必须是 YYYY-MM-DD 格式，收到：{value!r}") from exc


def normalize_iso_date(value: str | date, field_name: str = "日期") -> str:
    return parse_iso_date(value, field_name).isoformat()


def connect(db_path: str | Path) -> sqlite3.Connection:
    """打开（必要时创建）数据库连接。调用方负责 close。

    启用外键约束与 WAL（Write-Ahead Logging）+ busy_timeout：本地 Web 多个标签页
    同时读/短写时，读者不被写事务阻塞，写冲突最多等待 5 秒而非立刻报“database is locked”。
    """
    path = Path(db_path)
    if path.parent and not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """幂等建表。"""
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    conn.executescript(schema)
    conn.commit()


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()
