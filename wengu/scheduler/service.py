"""调度服务（C 角色）：批量录入对错、到期队列、卡片优先级。

与 sm2.py 的分工：
- sm2.py 是纯函数算法（可脱离数据库单测）；
- 本模块负责读写 SQLite、事务原子性与排序，不引入任何随机因素或系统时间依赖
  （业务日期全部由参数传入）。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import date

from ..cards.repository import get_card, get_cards_by_ids, get_class
from ..config import SchedulerConfig
from ..db import normalize_iso_date, parse_iso_date, utc_now
from ..models import Card, Cause, Grade, parse_grade
from .sm2 import ScheduleState, apply_review, compute_mastery, overdue_days

CAUSE_PRIORITY_WEIGHTS: dict[str, float] = {
    Cause.KNOWLEDGE_GAP.value: 1.2,
    Cause.CALCULATION.value: 0.7,
    Cause.MISREAD.value: 0.5,
    Cause.EXPRESSION.value: 0.4,
}


@dataclass(frozen=True)
class ReviewOutcome:
    card_id: int
    grade: Grade
    reviewed_on: str
    quality: int
    interval_before: int
    interval_after: int
    due_before: str
    due_after: str
    ef_before: float
    ef_after: float
    repetitions_after: int
    lapses_after: int
    streak_after: int
    mastery_after: int
    mastered_after: bool

    def to_dict(self) -> dict:
        data = asdict(self)
        data["grade"] = self.grade.value
        return data


@dataclass(frozen=True)
class DueItem:
    card: Card
    state: ScheduleState
    overdue_days: int
    priority: float


def _schedule_from_row(row: sqlite3.Row) -> ScheduleState:
    return ScheduleState(
        card_id=int(row["card_id"]),
        ease_factor=float(row["ease_factor"]),
        interval_days=int(row["interval_days"]),
        repetitions=int(row["repetitions"]),
        lapses=int(row["lapses"]),
        streak=int(row["streak"]),
        due_date=row["due_date"],
        last_review_date=row["last_review_date"],
        last_grade=Grade(row["last_grade"]) if row["last_grade"] else None,
        last_quality=int(row["last_quality"]) if row["last_quality"] is not None else None,
        mastered=bool(row["mastered"]),
        total_reviews=int(row["total_reviews"]),
    )


def get_schedule(conn, card_id: int) -> ScheduleState:
    row = conn.execute("SELECT * FROM schedules WHERE card_id = ?", (int(card_id),)).fetchone()
    if row is None:
        raise ValueError(f"卡片 #{card_id} 缺少调度状态")
    return _schedule_from_row(row)


def get_schedules(conn, card_ids: Sequence[int]) -> dict[int, ScheduleState]:
    """批量读取调度状态，返回 {card_id: ScheduleState}；用于组卷选卡等批量场景，避免 N+1 查询。"""
    ids = [int(card_id) for card_id in dict.fromkeys(card_ids)]
    if not ids:
        return {}
    placeholders = ", ".join("?" for _ in ids)
    rows = conn.execute(f"SELECT * FROM schedules WHERE card_id IN ({placeholders})", ids).fetchall()
    return {int(row["card_id"]): _schedule_from_row(row) for row in rows}


def compute_priority(card: Card, state: ScheduleState, overdue: int) -> float:
    """组卷/队列优先级：逾期越久、反复错得越多、难度越高、错因为知识没掌握，越靠前。

    纯函数，tie-break 由调用方用 due_date、card_id 保证确定性。
    """
    priority = (
        overdue * 0.8
        + state.lapses * 1.5
        + card.difficulty * 0.3
        + CAUSE_PRIORITY_WEIGHTS.get(card.cause.value, 0.0)
        + (0.5 if state.total_reviews == 0 else 0.0)
        - (2.0 if state.mastered else 0.0)
    )
    return round(priority, 4)


def _apply_one(
    conn,
    card: Card,
    grade: Grade,
    reviewed_on_iso: str,
    cfg: SchedulerConfig,
    paper_id: int | None,
) -> ReviewOutcome:
    if card.status != "active":
        raise ValueError(f"卡片 #{card.id} 已归档，不能录入复习结果")
    previous = get_schedule(conn, card.id)
    updated = apply_review(previous, grade, reviewed_on_iso, cfg)
    mastery = compute_mastery(updated, cfg)
    now = utc_now()
    conn.execute(
        """
        UPDATE schedules
        SET ease_factor = ?, interval_days = ?, repetitions = ?, lapses = ?, streak = ?,
            due_date = ?, last_review_date = ?, last_grade = ?, last_quality = ?,
            mastered = ?, total_reviews = ?, updated_at = ?
        WHERE card_id = ?
        """,
        (
            updated.ease_factor,
            updated.interval_days,
            updated.repetitions,
            updated.lapses,
            updated.streak,
            updated.due_date,
            updated.last_review_date,
            grade.value,
            updated.last_quality,
            1 if updated.mastered else 0,
            updated.total_reviews,
            now,
            card.id,
        ),
    )
    conn.execute("UPDATE cards SET mastery = ?, updated_at = ? WHERE id = ?", (mastery, now, card.id))
    conn.execute(
        """
        INSERT INTO reviews(card_id, reviewed_on, grade, quality, interval_after, due_after, ef_after, paper_id, created_at)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            card.id,
            reviewed_on_iso,
            grade.value,
            updated.last_quality,
            updated.interval_days,
            updated.due_date,
            updated.ease_factor,
            paper_id,
            now,
        ),
    )
    return ReviewOutcome(
        card_id=card.id,
        grade=grade,
        reviewed_on=reviewed_on_iso,
        quality=int(updated.last_quality or 0),
        interval_before=previous.interval_days,
        interval_after=updated.interval_days,
        due_before=previous.due_date,
        due_after=updated.due_date,
        ef_before=previous.ease_factor,
        ef_after=updated.ease_factor,
        repetitions_after=updated.repetitions,
        lapses_after=updated.lapses,
        streak_after=updated.streak,
        mastery_after=mastery,
        mastered_after=updated.mastered,
    )


def record_review(
    conn,
    card_id: int,
    grade: str | Grade,
    reviewed_on: str | date,
    *,
    paper_id: int | None = None,
    cfg: SchedulerConfig | None = None,
) -> ReviewOutcome:
    """录入单张卡片的复习结果（对/错），更新调度状态并写入复习记录。"""
    cfg = cfg or SchedulerConfig()
    parsed_grade = parse_grade(grade)
    reviewed_iso = normalize_iso_date(reviewed_on, "reviewed_on")
    with conn:
        card = get_card(conn, card_id)
        return _apply_one(conn, card, parsed_grade, reviewed_iso, cfg, paper_id)


def grade_batch(
    conn,
    entries: Iterable[tuple[int, str | Grade]],
    reviewed_on: str | date,
    *,
    paper_id: int | None = None,
    cfg: SchedulerConfig | None = None,
) -> list[ReviewOutcome]:
    """批量录入对/错（同一批同一日期）。

    事务语义：任一条目非法（卡片不存在、已归档、重复、结果非法）则整批不生效。
    """
    cfg = cfg or SchedulerConfig()
    reviewed_iso = normalize_iso_date(reviewed_on, "reviewed_on")
    parsed: list[tuple[int, Grade]] = []
    seen: set[int] = set()
    for card_id, grade in entries:
        cid = int(card_id)
        if cid in seen:
            raise ValueError(f"同一批次中卡片 #{cid} 重复出现")
        seen.add(cid)
        parsed.append((cid, parse_grade(grade)))
    if not parsed:
        raise ValueError("批量录入内容为空")
    with conn:
        cards = [get_card(conn, cid) for cid, _ in parsed]
        return [_apply_one(conn, card, grade, reviewed_iso, cfg, paper_id) for card, (_, grade) in zip(cards, parsed)]


def due_queue(
    conn,
    *,
    class_id: int,
    as_of: str | date,
    scope: str | None = None,
    student_id: int | None = None,
) -> list[DueItem]:
    """到期队列 API：返回 as_of 当天应当进入复习卷的卡片，按优先级确定性排序。

    排序键：(是否已掌握, -priority, due_date, card_id)；已掌握卡永远排在未掌握卡之后，
    避免“已掌握题被过度安排”。
    """
    as_of_iso = normalize_iso_date(as_of, "as_of")
    as_of_date = parse_iso_date(as_of_iso)
    if scope == "common" and student_id is not None:
        raise ValueError("scope='common' 与 student_id 不能同时指定")
    get_class(conn, class_id)

    # 到期筛选、归属过滤全部下推到 SQL；不再把整班卡片捞到 Python 再过滤
    sql = """
        SELECT s.*
        FROM schedules s
        JOIN cards c ON c.id = s.card_id
        WHERE c.class_id = ? AND c.status = 'active' AND s.due_date <= ?
    """
    params: list[object] = [int(class_id), as_of_iso]
    if scope is not None:
        if scope == "common":
            sql += " AND c.student_id IS NULL"
        elif scope == "personal":
            sql += " AND c.student_id IS NOT NULL"
        else:
            raise ValueError("scope 只能是 'common' 或 'personal'")
    if student_id is not None:
        sql += " AND c.student_id = ?"
        params.append(int(student_id))
    states = [_schedule_from_row(row) for row in conn.execute(sql, params).fetchall()]
    if not states:
        return []
    cards_by_id = {card.id: card for card in get_cards_by_ids(conn, [state.card_id for state in states])}

    items: list[DueItem] = []
    for state in states:
        card = cards_by_id[state.card_id]
        overdue = overdue_days(state, as_of_date)
        items.append(
            DueItem(card=card, state=state, overdue_days=overdue, priority=compute_priority(card, state, overdue))
        )
    items.sort(key=lambda item: (item.state.mastered, -item.priority, item.state.due_date, item.card.id))
    return items
