"""数据维护：一致性备份、恢复与班级数据导出（JSON / CSV）。

备份使用 SQLite 官方 backup API（而非直接复制文件），因此在数据库被打开或有
未合并日志时也能得到一致快照；恢复前会校验备份完整性，覆盖已有数据库前自动
再备份一份当前数据。
"""

from __future__ import annotations

import csv
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from .cards.repository import get_class, list_cards_with_schedule, list_students
from .config import Settings
from .db import connect, utc_now

_REQUIRED_TABLES = ("classes", "students", "cards", "schedules", "reviews", "ocr_drafts", "papers", "meta")
_COUNT_TABLES = ("classes", "students", "cards", "reviews")
_CARD_CSV_FIELDS = [
    "id",
    "class_id",
    "student_id",
    "student_name",
    "scope",
    "stem",
    "answer",
    "analysis",
    "cause",
    "cause_label",
    "difficulty",
    "mastery",
    "status",
    "primary_point_path",
    "knowledge_points",
    "created_at",
    "updated_at",
    "source_draft_id",
    "due_date",
    "interval_days",
    "ease_factor",
    "repetitions",
    "lapses",
    "streak",
    "mastered",
    "total_reviews",
    "last_review_date",
    "last_grade",
]
_REVIEW_CSV_FIELDS = [
    "id",
    "card_id",
    "reviewed_on",
    "grade",
    "quality",
    "interval_after",
    "due_after",
    "ef_after",
    "paper_id",
    "created_at",
]


def _integrity(conn: sqlite3.Connection) -> str:
    rows = conn.execute("PRAGMA integrity_check").fetchall()
    if len(rows) == 1 and str(rows[0][0]).lower() == "ok":
        return "ok"
    return "; ".join(str(row[0]) for row in rows[:3]) or "unknown"


def _counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in _COUNT_TABLES
    }


def _unique_backup_path(out_dir: Path, name: str | None) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    if name is not None:
        candidate = name.strip()
        if (
            not candidate
            or Path(candidate).name != candidate
            or "/" in candidate
            or "\\" in candidate
            or candidate in {".", ".."}
        ):
            raise ValueError("备份文件名不能包含路径或非法字符")
        if not candidate.lower().endswith(".db"):
            candidate += ".db"
        target = out_dir / candidate
        if target.exists():
            raise ValueError(f"备份文件已存在：{target}")
        return target
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = out_dir / f"wengu_backup_{stamp}.db"
    index = 2
    while target.exists():
        target = out_dir / f"wengu_backup_{stamp}_{index}.db"
        index += 1
    return target


def backup_database(
    settings: Settings,
    *,
    out_dir: str | Path | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    """生成一致性数据库备份并校验完整性。返回 path / size_bytes / integrity / counts。"""
    db_path = Path(settings.db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"数据库不存在：{db_path}（请先运行 wengu init）")
    out = Path(out_dir).expanduser() if out_dir else Path(settings.home) / "backups"
    target = _unique_backup_path(out, name)
    source = connect(db_path)
    try:
        dest = sqlite3.connect(str(target))
        try:
            source.backup(dest)
            dest.commit()
            # 备份文件规范化为单文件（DELETE 日志模式），避免 WAL 标志导致移动/只读打开时依赖 -wal/-shm
            dest.execute("PRAGMA journal_mode = DELETE")
            dest.commit()
            integrity = _integrity(dest)
            if integrity != "ok":
                raise ValueError(f"备份完整性校验失败：{integrity}")
            counts = _counts(dest)
        finally:
            dest.close()
    except Exception:
        target.unlink(missing_ok=True)
        raise
    finally:
        source.close()
    return {
        "path": str(target),
        "size_bytes": target.stat().st_size,
        "integrity": integrity,
        "counts": counts,
    }


def _open_backup_source(backup_file: str | Path) -> sqlite3.Connection:
    src_path = Path(backup_file).expanduser()
    if not src_path.exists():
        raise FileNotFoundError(f"备份文件不存在：{src_path}")
    if not src_path.is_file():
        raise ValueError(f"备份路径不是文件：{src_path}")
    source: sqlite3.Connection | None = None
    try:
        source = sqlite3.connect(str(src_path))
        tables = {
            row[0]
            for row in source.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        missing = sorted(set(_REQUIRED_TABLES) - tables)
        if missing:
            source.close()
            raise ValueError(f"不是有效的温故备份文件：缺少数据表 {', '.join(missing)}")
        integrity = _integrity(source)
        if integrity != "ok":
            source.close()
            raise ValueError(f"备份文件完整性校验失败：{integrity}")
        return source
    except sqlite3.DatabaseError as exc:
        if source is not None:
            source.close()
        raise ValueError(f"无法读取备份文件（不是有效的 SQLite 数据库）：{src_path}") from exc


def restore_database(
    settings: Settings, backup_file: str | Path, *, force: bool = False
) -> dict[str, Any]:
    """从备份恢复数据库。目标已存在时必须显式 force；覆盖前会自动备份当前数据库。"""
    src_path = Path(backup_file).expanduser()
    target_path = Path(settings.db_path)
    if src_path.exists() and target_path.exists() and src_path.resolve() == target_path.resolve():
        raise ValueError("备份文件与当前数据库是同一个文件，无需恢复")
    settings.ensure_dirs()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    source = _open_backup_source(src_path)
    safety_backup: str | None = None
    target_had_data = target_path.exists() and target_path.stat().st_size > 0
    try:
        if target_had_data:
            if not force:
                raise ValueError(
                    f"目标数据库已存在：{target_path}。如确认覆盖，请加 --force（覆盖前会自动备份当前数据库）"
                )
            safety_backup = backup_database(settings)["path"]
        dest = sqlite3.connect(str(target_path))
        try:
            source.backup(dest)
            dest.commit()
            # 恢复后的空闲数据库保持单文件形态；下次 connect() 会自动启用 WAL
            dest.execute("PRAGMA journal_mode = DELETE")
            dest.commit()
            integrity = _integrity(dest)
            if integrity != "ok":
                raise ValueError(f"恢复后完整性校验失败：{integrity}")
            counts = _counts(dest)
        finally:
            dest.close()
    except Exception:
        if not target_had_data:
            target_path.unlink(missing_ok=True)
        raise
    finally:
        source.close()
    return {
        "path": str(target_path),
        "restored_from": str(src_path),
        "safety_backup": safety_backup,
        "integrity": integrity,
        "counts": counts,
    }


def export_class_data(
    conn, class_id: int, *, out_dir: str | Path, fmt: str = "json"
) -> dict[str, Any]:
    """导出某个班级的学生、错题卡片（含调度状态）与复习记录到 JSON 或 CSV。"""
    if fmt not in ("json", "csv"):
        raise ValueError("导出格式只能是 json 或 csv")
    classroom = get_class(conn, class_id)
    students = list_students(conn, class_id)
    student_names = {s.id: s.name for s in students}
    raw_cards = list_cards_with_schedule(conn, class_id=class_id, status=None)
    extra_rows = conn.execute(
        "SELECT id, created_at, updated_at, source_draft_id FROM cards WHERE class_id = ?",
        (int(class_id),),
    ).fetchall()
    extra_by_card = {
        int(row["id"]): {
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "source_draft_id": row["source_draft_id"],
        }
        for row in extra_rows
    }
    cards: list[dict[str, Any]] = []
    for item in raw_cards:
        card = dict(item)
        card["student_name"] = (
            student_names.get(card["student_id"]) if card["student_id"] is not None else None
        )
        card.update(extra_by_card.get(card["id"], {}))
        cards.append(card)
    review_rows = conn.execute(
        """
        SELECT r.id, r.card_id, r.reviewed_on, r.grade, r.quality, r.interval_after, r.due_after,
               r.ef_after, r.paper_id, r.created_at
        FROM reviews r
        JOIN cards c ON c.id = r.card_id
        WHERE c.class_id = ?
        ORDER BY r.reviewed_on, r.id
        """,
        (int(class_id),),
    ).fetchall()
    reviews = [dict(row) for row in review_rows]
    counts = {"students": len(students), "cards": len(cards), "reviews": len(reviews)}
    out = Path(out_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    files: list[str] = []
    if fmt == "json":
        payload = {
            "schema": "wengu-export-v1",
            "exported_at": utc_now(),
            "class": {"id": classroom.id, "name": classroom.name, "grade": classroom.grade},
            "students": [
                {"id": s.id, "class_id": s.class_id, "name": s.name, "student_no": s.student_no}
                for s in students
            ],
            "cards": cards,
            "reviews": reviews,
            "counts": counts,
        }
        path = out / f"class{class_id}_export.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        files.append(str(path))
    else:
        cards_path = out / f"class{class_id}_cards.csv"
        with cards_path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=_CARD_CSV_FIELDS, extrasaction="ignore")
            writer.writeheader()
            for card in cards:
                row = {field: card.get(field) for field in _CARD_CSV_FIELDS}
                row["knowledge_points"] = "；".join(
                    kp["path"] for kp in card.get("knowledge_points", [])
                )
                row["mastered"] = 1 if card.get("mastered") else 0
                writer.writerow(row)
        files.append(str(cards_path))
        reviews_path = out / f"class{class_id}_reviews.csv"
        with reviews_path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=_REVIEW_CSV_FIELDS, extrasaction="ignore")
            writer.writeheader()
            for review in reviews:
                writer.writerow({field: review.get(field) for field in _REVIEW_CSV_FIELDS})
        files.append(str(reviews_path))
    return {"format": fmt, "files": files, "counts": counts, "out_dir": str(out)}
