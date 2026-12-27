"""SQLite 连接配置与 WAL 行为测试：并发读写不互锁、备份单文件自包含、恢复后重新启用 WAL。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from wengu.cards import repository as repo
from wengu.config import Settings
from wengu.db import connect, init_db
from wengu.maintenance import backup_database, restore_database


def test_connect_enables_wal_busy_timeout_and_foreign_keys(tmp_path):
    db_path = tmp_path / "db" / "wengu.db"
    conn = connect(db_path)
    try:
        assert db_path.exists()
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2  # 保持 FULL，不降低落盘保证

        second = connect(db_path)
        try:
            assert second.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
            assert second.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        finally:
            second.close()
    finally:
        conn.close()
    assert not db_path.with_name("wengu.db-wal").exists()  # 最后一个连接关闭后 WAL 被合并清理


def test_wal_allows_writer_commit_while_reader_snapshot_open(tmp_path):
    db_path = tmp_path / "wengu.db"
    setup = connect(db_path)
    try:
        init_db(setup)
        with setup:
            repo.create_class(setup, "原有班")
    finally:
        setup.close()

    reader = connect(db_path)
    writer = connect(db_path)
    try:
        reader.execute("BEGIN")
        assert reader.execute("SELECT COUNT(*) FROM classes").fetchone()[0] == 1

        # 读者持有旧快照未结束时，写者仍可提交（WAL 下不会被读者阻塞）
        with writer:
            repo.create_class(writer, "并发写入班")

        # 读者继续看到事务开始时的快照；新连接可见新数据
        assert reader.execute("SELECT COUNT(*) FROM classes").fetchone()[0] == 1
        reader.rollback()
        assert [row["name"] for row in reader.execute("SELECT name FROM classes ORDER BY id")] == [
            "原有班",
            "并发写入班",
        ]
    finally:
        reader.close()
        writer.close()


def test_wal_backup_is_self_contained_and_restore_reopens_wal(tmp_path):
    settings = Settings.load(home=tmp_path / "home")
    settings.ensure_dirs()
    conn = connect(settings.db_path)
    try:
        init_db(conn)
        with conn:
            repo.create_class(conn, "原始班")
    finally:
        conn.close()

    first = backup_database(settings, out_dir=tmp_path / "bk", name="snap")
    backup_path = Path(first["path"])
    assert backup_path.name == "snap.db" and first["integrity"] == "ok"

    # 模拟真实运行：另一个连接写入已提交但尚未 checkpoint 的数据（位于 -wal）
    writer = connect(settings.db_path)
    try:
        with writer:
            repo.create_class(writer, "写入后未 checkpoint 班")
        assert (settings.db_path.parent / "wengu.db-wal").exists()
        report = backup_database(settings, out_dir=tmp_path / "bk2", name="snap2")
    finally:
        writer.close()
    snap = Path(report["path"])
    assert report["counts"]["classes"] == 2  # 备份包含 WAL 中尚未 checkpoint 的提交
    assert [p.name for p in snap.parent.iterdir()] == ["snap2.db"]  # 备份产物为单个 .db，无 -wal/-shm

    # 只把 .db 文件移到新目录并以只读方式打开：仍可完整读取（单文件自包含）
    moved_dir = tmp_path / "moved"
    moved_dir.mkdir()
    moved = moved_dir / "snap2.db"
    snap.replace(moved)
    ro = sqlite3.connect(f"file:{moved.as_posix()}?mode=ro", uri=True)
    try:
        assert ro.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
        assert ro.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert [row[0] for row in ro.execute("SELECT name FROM classes ORDER BY id")] == [
            "原始班",
            "写入后未 checkpoint 班",
        ]
    finally:
        ro.close()
    assert [p.name for p in moved_dir.iterdir()] == ["snap2.db"]

    # 当前数据库继续写入脏数据 → 带 --force 从备份恢复
    live = connect(settings.db_path)
    with live:
        repo.create_class(live, "脏数据班")
    live.close()
    restored = restore_database(settings, moved, force=True)
    assert restored["integrity"] == "ok" and restored["counts"]["classes"] == 2
    assert restored["safety_backup"] is not None

    # 恢复后的空闲数据库为单文件；下一次 connect() 自动重新启用 WAL 且读回快照数据
    assert not settings.db_path.with_name("wengu.db-wal").exists()
    assert not settings.db_path.with_name("wengu.db-shm").exists()
    again = connect(settings.db_path)
    try:
        assert again.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert [row["name"] for row in again.execute("SELECT name FROM classes ORDER BY id")] == [
            "原始班",
            "写入后未 checkpoint 班",
        ]
    finally:
        again.close()
