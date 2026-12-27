"""卡片数据仓储（B 角色）：班级、学生、错题卡片、校对队列、试卷记录。

约定：本模块的写函数不自动提交事务；调用方应使用 ``with conn:`` 包裹，
或调用 ``wengu.cards.service`` / ``wengu.scheduler.service`` 中已带事务的公开接口。
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from datetime import date

from ..config import SchedulerConfig
from ..db import normalize_iso_date, today_iso, utc_now
from ..models import (
    Card,
    CardKnowledgePoint,
    Cause,
    ClassRoom,
    Draft,
    DraftStatus,
    Grade,
    PaperKind,
    PaperRecord,
    Student,
    parse_cause,
)
from ..scheduler.sm2 import initial_state

_SCOPE_COMMON = "common"
_SCOPE_PERSONAL = "personal"


class _Unset:
    """哨兵类型：区分“未传参”与显式传 None（改为班级共性）。"""


_UNSET = _Unset()


# ---------------------------------------------------------------------------
# 班级与学生
# ---------------------------------------------------------------------------
def create_class(conn, name: str, grade: str = "", created_at: str | None = None) -> int:
    name = (name or "").strip()
    if not name:
        raise ValueError("班级名称不能为空")
    cursor = conn.execute(
        "INSERT INTO classes(name, grade, created_at) VALUES(?, ?, ?)",
        (name, (grade or "").strip(), created_at or utc_now()),
    )
    return int(cursor.lastrowid)


def get_class(conn, class_id: int) -> ClassRoom:
    row = conn.execute("SELECT id, name, grade FROM classes WHERE id = ?", (int(class_id),)).fetchone()
    if row is None:
        raise ValueError(f"班级不存在：id={class_id}")
    return ClassRoom(id=int(row["id"]), name=row["name"], grade=row["grade"])


def list_classes(conn) -> list[ClassRoom]:
    rows = conn.execute("SELECT id, name, grade FROM classes ORDER BY id").fetchall()
    return [ClassRoom(id=int(r["id"]), name=r["name"], grade=r["grade"]) for r in rows]


def create_student(conn, class_id: int, name: str, student_no: str = "", created_at: str | None = None) -> int:
    get_class(conn, class_id)
    name = (name or "").strip()
    if not name:
        raise ValueError("学生姓名不能为空")
    student_no = (student_no or "").strip()
    if not student_no:
        # 未显式提供学号时自动生成班内序号，避免 UNIQUE(class_id, student_no) 冲突
        count = conn.execute("SELECT COUNT(*) AS c FROM students WHERE class_id = ?", (int(class_id),)).fetchone()["c"]
        student_no = f"{int(count) + 1:02d}"
    try:
        cursor = conn.execute(
            "INSERT INTO students(class_id, name, student_no, created_at) VALUES(?, ?, ?, ?)",
            (int(class_id), name, student_no, created_at or utc_now()),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError(f"学号 {student_no!r} 在该班级中已存在") from exc
    return int(cursor.lastrowid)


def get_student(conn, student_id: int) -> Student:
    row = conn.execute(
        "SELECT id, class_id, name, student_no FROM students WHERE id = ?", (int(student_id),)
    ).fetchone()
    if row is None:
        raise ValueError(f"学生不存在：id={student_id}")
    return Student(id=int(row["id"]), class_id=int(row["class_id"]), name=row["name"], student_no=row["student_no"])


def list_students(conn, class_id: int) -> list[Student]:
    rows = conn.execute(
        "SELECT id, class_id, name, student_no FROM students WHERE class_id = ? ORDER BY student_no, id",
        (int(class_id),),
    ).fetchall()
    return [
        Student(id=int(r["id"]), class_id=int(r["class_id"]), name=r["name"], student_no=r["student_no"])
        for r in rows
    ]


# ---------------------------------------------------------------------------
# 错题卡片
# ---------------------------------------------------------------------------
def _validate_point_ids(conn, point_ids: Sequence[int]) -> list[int]:
    seen: list[int] = []
    for raw in point_ids:
        point_id = int(raw)
        if point_id in seen:
            continue
        row = conn.execute("SELECT id FROM knowledge_points WHERE id = ?", (point_id,)).fetchone()
        if row is None:
            raise ValueError(f"知识点不存在：id={point_id}")
        seen.append(point_id)
    return seen


def _card_from_row_and_points(row: sqlite3.Row, points: tuple[CardKnowledgePoint, ...]) -> Card:
    return Card(
        id=int(row["id"]),
        class_id=int(row["class_id"]),
        student_id=int(row["student_id"]) if row["student_id"] is not None else None,
        stem=row["stem"],
        answer=row["answer"],
        analysis=row["analysis"],
        cause=parse_cause(row["cause"]),
        difficulty=int(row["difficulty"]),
        status=row["status"],
        mastery=int(row["mastery"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        knowledge_points=points,
        source_draft_id=int(row["source_draft_id"]) if row["source_draft_id"] is not None else None,
    )


def _load_points_by_card(conn, card_ids: Sequence[int]) -> dict[int, tuple[CardKnowledgePoint, ...]]:
    """一次查询批量加载多张卡片的知识点，避免列表接口 N+1 查询。"""
    ids = [int(card_id) for card_id in dict.fromkeys(card_ids)]
    if not ids:
        return {}
    placeholders = ", ".join("?" for _ in ids)
    kp_rows = conn.execute(
        f"""
        SELECT ckp.card_id, ckp.point_id, kp.path, ckp.is_primary
        FROM card_knowledge_points ckp
        JOIN knowledge_points kp ON kp.id = ckp.point_id
        WHERE ckp.card_id IN ({placeholders})
        ORDER BY ckp.is_primary DESC, ckp.point_id ASC
        """,
        ids,
    ).fetchall()
    grouped: dict[int, list[CardKnowledgePoint]] = defaultdict(list)
    for row in kp_rows:
        grouped[int(row["card_id"])].append(
            CardKnowledgePoint(
                point_id=int(row["point_id"]), path=row["path"], is_primary=bool(row["is_primary"])
            )
        )
    return {card_id: tuple(grouped.get(card_id, ())) for card_id in ids}


def _cards_from_rows(conn, rows: Sequence[sqlite3.Row]) -> list[Card]:
    row_list = list(rows)
    if not row_list:
        return []
    points_by_card = _load_points_by_card(conn, [int(row["id"]) for row in row_list])
    return [
        _card_from_row_and_points(row, points_by_card.get(int(row["id"]), ())) for row in row_list
    ]


def _card_from_row(conn, row: sqlite3.Row) -> Card:
    points = _load_points_by_card(conn, [int(row["id"])]).get(int(row["id"]), ())
    return _card_from_row_and_points(row, points)


def create_card(
    conn,
    *,
    class_id: int,
    stem: str,
    answer: str = "",
    analysis: str = "",
    cause: str | Cause,
    knowledge_point_ids: Sequence[int] = (),
    difficulty: int = 3,
    student_id: int | None = None,
    created_on: str | date | None = None,
    created_at: str | None = None,
    source_draft_id: int | None = None,
    cfg: SchedulerConfig | None = None,
) -> int:
    """创建错题卡片并初始化调度状态。返回卡片 id。不提交事务。"""
    cfg = cfg or SchedulerConfig()
    get_class(conn, class_id)
    if student_id is not None:
        student = get_student(conn, student_id)
        if student.class_id != int(class_id):
            raise ValueError("所选学生不属于该班级")
    stem = (stem or "").strip()
    if not stem:
        raise ValueError("题干不能为空")
    parsed_cause = parse_cause(cause)
    if not isinstance(difficulty, int) or not 1 <= difficulty <= 5:
        raise ValueError("难度必须是 1~5 的整数")
    point_ids = _validate_point_ids(conn, knowledge_point_ids)

    entry_date = normalize_iso_date(created_on, "created_on") if created_on is not None else today_iso()
    now = created_at or (f"{entry_date}T00:00:00+00:00" if created_on is not None else utc_now())
    cursor = conn.execute(
        """
        INSERT INTO cards(class_id, student_id, stem, answer, analysis, cause, difficulty, status,
                          mastery, source_draft_id, created_at, updated_at)
        VALUES(?, ?, ?, ?, ?, ?, ?, 'active', 0, ?, ?, ?)
        """,
        (
            int(class_id),
            int(student_id) if student_id is not None else None,
            stem,
            (answer or "").strip(),
            (analysis or "").strip(),
            parsed_cause.value,
            int(difficulty),
            source_draft_id,
            now,
            now,
        ),
    )
    card_id = int(cursor.lastrowid)
    for index, point_id in enumerate(point_ids):
        conn.execute(
            "INSERT INTO card_knowledge_points(card_id, point_id, is_primary) VALUES(?, ?, ?)",
            (card_id, point_id, 1 if index == 0 else 0),
        )
    state = initial_state(card_id, entry_date, cfg)
    conn.execute(
        """
        INSERT INTO schedules(card_id, ease_factor, interval_days, repetitions, lapses, streak, due_date,
                              mastered, total_reviews, updated_at)
        VALUES(?, ?, 0, 0, 0, 0, ?, 0, 0, ?)
        """,
        (card_id, state.ease_factor, state.due_date, now),
    )
    return card_id


def update_card(
    conn,
    card_id: int,
    *,
    stem: str | None = None,
    answer: str | None = None,
    analysis: str | None = None,
    cause: str | Cause | None = None,
    difficulty: int | None = None,
    knowledge_point_ids: Sequence[int] | None = None,
    student_id: int | None | _Unset = _UNSET,
) -> None:
    """修改卡片内容字段（不影响调度状态）。student_id 传 None 改为班级共性；不传表示不变。不提交事务。"""
    card = get_card(conn, card_id)
    fields: list[str] = []
    params: list[object] = []
    if student_id is not _UNSET:
        if student_id is not None:
            student = get_student(conn, int(student_id))
            if student.class_id != card.class_id:
                raise ValueError("所选学生不属于该班级")
        fields.append("student_id = ?")
        params.append(int(student_id) if student_id is not None else None)
    if stem is not None:
        stem = stem.strip()
        if not stem:
            raise ValueError("题干不能为空")
        fields.append("stem = ?")
        params.append(stem)
    if answer is not None:
        fields.append("answer = ?")
        params.append(answer.strip())
    if analysis is not None:
        fields.append("analysis = ?")
        params.append(analysis.strip())
    if cause is not None:
        fields.append("cause = ?")
        params.append(parse_cause(cause).value)
    if difficulty is not None:
        if not isinstance(difficulty, int) or not 1 <= difficulty <= 5:
            raise ValueError("难度必须是 1~5 的整数")
        fields.append("difficulty = ?")
        params.append(int(difficulty))
    if knowledge_point_ids is not None:
        point_ids = _validate_point_ids(conn, knowledge_point_ids)
        conn.execute("DELETE FROM card_knowledge_points WHERE card_id = ?", (int(card_id),))
        for index, point_id in enumerate(point_ids):
            conn.execute(
                "INSERT INTO card_knowledge_points(card_id, point_id, is_primary) VALUES(?, ?, ?)",
                (int(card_id), point_id, 1 if index == 0 else 0),
            )
    fields.append("updated_at = ?")
    params.append(utc_now())
    params.append(int(card_id))
    conn.execute(f"UPDATE cards SET {', '.join(fields)} WHERE id = ?", params)


def archive_card(conn, card_id: int) -> None:
    get_card(conn, card_id)
    conn.execute("UPDATE cards SET status = 'archived', updated_at = ? WHERE id = ?", (utc_now(), int(card_id)))


def get_card(conn, card_id: int) -> Card:
    row = conn.execute("SELECT * FROM cards WHERE id = ?", (int(card_id),)).fetchone()
    if row is None:
        raise ValueError(f"错题卡片不存在：id={card_id}")
    return _card_from_row(conn, row)


def get_cards_by_ids(conn, card_ids: Sequence[int]) -> list[Card]:
    """按给定顺序批量取卡（允许重复 id）；任一张不存在即报错。用于调度队列等批量场景。"""
    ids = [int(card_id) for card_id in card_ids]
    if not ids:
        return []
    unique_ids = list(dict.fromkeys(ids))
    placeholders = ", ".join("?" for _ in unique_ids)
    rows = conn.execute(f"SELECT * FROM cards WHERE id IN ({placeholders})", unique_ids).fetchall()
    cards_by_id = {card.id: card for card in _cards_from_rows(conn, rows)}
    missing = [card_id for card_id in unique_ids if card_id not in cards_by_id]
    if missing:
        raise ValueError(f"错题卡片不存在：id={missing[0]}")
    return [cards_by_id[card_id] for card_id in ids]


def list_cards(
    conn,
    *,
    class_id: int | None = None,
    scope: str | None = None,
    student_id: int | None = None,
    status: str = "active",
    created_on_or_before: str | date | None = None,
) -> list[Card]:
    """列出卡片。scope='common' 仅班级共性卡；scope='personal' 仅个人卡；student_id 精确过滤。

    created_on_or_before 按录入日期（created_at 的日期部分）做 SQL 过滤，供学情报告按截止日筛选。
    """
    where: list[str] = []
    params: list[object] = []
    if class_id is not None:
        where.append("class_id = ?")
        params.append(int(class_id))
    if scope is not None:
        if scope == _SCOPE_COMMON:
            where.append("student_id IS NULL")
        elif scope == _SCOPE_PERSONAL:
            where.append("student_id IS NOT NULL")
        else:
            raise ValueError("scope 只能是 'common' 或 'personal'")
    if student_id is not None:
        where.append("student_id = ?")
        params.append(int(student_id))
    if status is not None:
        where.append("status = ?")
        params.append(status)
    if created_on_or_before is not None:
        where.append("substr(created_at, 1, 10) <= ?")
        params.append(normalize_iso_date(created_on_or_before, "created_on_or_before"))
    sql = "SELECT * FROM cards"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id"
    rows = conn.execute(sql, params).fetchall()
    return _cards_from_rows(conn, rows)


def list_cards_with_schedule(
    conn,
    *,
    class_id: int | None = None,
    scope: str | None = None,
    student_id: int | None = None,
    status: str = "active",
    created_on_or_before: str | date | None = None,
) -> list[dict]:
    """卡片 + 调度摘要（供 Web 列表与 CLI 展示）。批量查询知识与调度，避免 N+1。"""
    cards = list_cards(
        conn,
        class_id=class_id,
        scope=scope,
        student_id=student_id,
        status=status,
        created_on_or_before=created_on_or_before,
    )
    if not cards:
        return []
    card_ids = [card.id for card in cards]
    placeholders = ", ".join("?" for _ in card_ids)
    schedule_rows = conn.execute(
        f"SELECT * FROM schedules WHERE card_id IN ({placeholders})", card_ids
    ).fetchall()
    schedules_by_card = {int(row["card_id"]): row for row in schedule_rows}

    result: list[dict] = []
    for card in cards:
        sched = schedules_by_card.get(card.id)
        primary = card.primary_point
        result.append(
            {
                "id": card.id,
                "class_id": card.class_id,
                "student_id": card.student_id,
                "scope": card.scope,
                "stem": card.stem,
                "answer": card.answer,
                "analysis": card.analysis,
                "cause": card.cause.value,
                "cause_label": card.cause.label,
                "difficulty": card.difficulty,
                "status": card.status,
                "mastery": card.mastery,
                "primary_point_path": primary.path if primary else None,
                "knowledge_points": [
                    {"point_id": kp.point_id, "path": kp.path, "is_primary": kp.is_primary}
                    for kp in card.knowledge_points
                ],
                "due_date": sched["due_date"] if sched else None,
                "interval_days": int(sched["interval_days"]) if sched else None,
                "ease_factor": float(sched["ease_factor"]) if sched else None,
                "repetitions": int(sched["repetitions"]) if sched else None,
                "lapses": int(sched["lapses"]) if sched else None,
                "streak": int(sched["streak"]) if sched else None,
                "total_reviews": int(sched["total_reviews"]) if sched else None,
                "last_review_date": sched["last_review_date"] if sched else None,
                "last_grade": sched["last_grade"] if sched else None,
                "mastered": bool(sched["mastered"]) if sched else False,
            }
        )
    return result


# ---------------------------------------------------------------------------
# 校对队列（OCR 草稿）
# ---------------------------------------------------------------------------
def _draft_from_row(row: sqlite3.Row) -> Draft:
    return Draft(
        id=int(row["id"]),
        batch_id=int(row["batch_id"]),
        class_id=int(row["class_id"]),
        region_index=int(row["region_index"]),
        source_image=row["source_image"],
        crop_path=row["crop_path"],
        bbox=tuple(int(v) for v in json.loads(row["bbox"])),
        ocr_text=row["ocr_text"],
        ocr_confidence=float(row["ocr_confidence"]) if row["ocr_confidence"] is not None else None,
        engine=row["engine"],
        status=DraftStatus(row["status"]),
        created_at=row["created_at"],
        confirmed_card_id=int(row["confirmed_card_id"]) if row["confirmed_card_id"] is not None else None,
    )


_DRAFT_SELECT = """
SELECT d.*, b.class_id AS class_id
FROM ocr_drafts d
JOIN ocr_batches b ON b.id = d.batch_id
"""


def get_draft(conn, draft_id: int) -> Draft:
    row = conn.execute(f"{_DRAFT_SELECT} WHERE d.id = ?", (int(draft_id),)).fetchone()
    if row is None:
        raise ValueError(f"校对草稿不存在：id={draft_id}")
    return _draft_from_row(row)


def list_drafts(conn, status: str | DraftStatus | None = "pending", class_id: int | None = None) -> list[Draft]:
    where: list[str] = []
    params: list[object] = []
    if status is not None:
        where.append("d.status = ?")
        params.append(status.value if isinstance(status, DraftStatus) else str(status))
    if class_id is not None:
        where.append("b.class_id = ?")
        params.append(int(class_id))
    sql = _DRAFT_SELECT
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY d.batch_id, d.region_index, d.id"
    return [_draft_from_row(row) for row in conn.execute(sql, params).fetchall()]


def count_drafts(conn, status: str | DraftStatus = DraftStatus.PENDING) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM ocr_drafts WHERE status = ?",
        (status.value if isinstance(status, DraftStatus) else str(status),),
    ).fetchone()
    return int(row["c"])


def get_last_confirmed_draft(conn, class_id: int | None = None) -> Draft | None:
    """最近一次“确认入库”的草稿（按确认时间倒序；同秒按 id 倒序）。供“撤销上次确认”使用。"""
    sql = _DRAFT_SELECT + " WHERE d.status = 'confirmed' AND d.confirmed_card_id IS NOT NULL"
    params: list[object] = []
    if class_id is not None:
        sql += " AND b.class_id = ?"
        params.append(int(class_id))
    sql += " ORDER BY COALESCE(d.reviewed_at, '') DESC, d.id DESC LIMIT 1"
    row = conn.execute(sql, params).fetchone()
    return _draft_from_row(row) if row is not None else None


# ---------------------------------------------------------------------------
# 试卷记录与复习记录查询
# ---------------------------------------------------------------------------
def save_paper(
    conn,
    *,
    class_id: int,
    kind: str | PaperKind,
    student_id: int | None,
    title: str,
    paper_date: str | date,
    card_ids: Sequence[int],
    pdf_path: str,
    created_at: str | None = None,
) -> int:
    """登记一份已生成的复习卷及其题目顺序。不提交事务。"""
    parsed_kind = kind if isinstance(kind, PaperKind) else PaperKind(kind)
    date_iso = normalize_iso_date(paper_date, "paper_date")
    now = created_at or utc_now()
    cursor = conn.execute(
        """
        INSERT INTO papers(class_id, kind, student_id, title, paper_date, question_count, card_ids, pdf_path, created_at)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            int(class_id),
            parsed_kind.value,
            int(student_id) if student_id is not None else None,
            title,
            date_iso,
            len(card_ids),
            json.dumps([int(c) for c in card_ids]),
            str(pdf_path),
            now,
        ),
    )
    paper_id = int(cursor.lastrowid)
    for position, card_id in enumerate(card_ids, start=1):
        conn.execute(
            "INSERT INTO paper_items(paper_id, card_id, position) VALUES(?, ?, ?)",
            (paper_id, int(card_id), position),
        )
    return paper_id


def _paper_from_row(row: sqlite3.Row) -> PaperRecord:
    return PaperRecord(
        id=int(row["id"]),
        class_id=int(row["class_id"]),
        kind=PaperKind(row["kind"]),
        student_id=int(row["student_id"]) if row["student_id"] is not None else None,
        title=row["title"],
        paper_date=row["paper_date"],
        question_count=int(row["question_count"]),
        card_ids=tuple(int(v) for v in json.loads(row["card_ids"])),
        pdf_path=row["pdf_path"],
        created_at=row["created_at"],
    )


def get_paper(conn, paper_id: int) -> PaperRecord:
    row = conn.execute("SELECT * FROM papers WHERE id = ?", (int(paper_id),)).fetchone()
    if row is None:
        raise ValueError(f"试卷记录不存在：id={paper_id}")
    return _paper_from_row(row)


def list_papers(conn, class_id: int | None = None) -> list[PaperRecord]:
    if class_id is None:
        rows = conn.execute("SELECT * FROM papers ORDER BY id").fetchall()
    else:
        rows = conn.execute("SELECT * FROM papers WHERE class_id = ? ORDER BY id", (int(class_id),)).fetchall()
    return [_paper_from_row(row) for row in rows]


def list_reviews(conn, card_id: int | None = None) -> list[dict]:
    sql = """
        SELECT r.*, c.class_id AS class_id, c.student_id AS student_id
        FROM reviews r JOIN cards c ON c.id = r.card_id
    """
    params: list[object] = []
    if card_id is not None:
        sql += " WHERE r.card_id = ?"
        params.append(int(card_id))
    sql += " ORDER BY r.reviewed_on, r.id"
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def grade_value(value: str | Grade) -> str:
    return value.value if isinstance(value, Grade) else str(value)
