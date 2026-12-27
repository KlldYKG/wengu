"""调度服务（C 角色）：批量录入对错、到期队列、卡片优先级。

与 sm2.py 的分工：
- sm2.py 是纯函数算法（可脱离数据库单测）；
- 本模块负责读写 SQLite、事务原子性与排序，不引入任何随机因素或系统时间依赖
  （业务日期全部由参数传入）。
"""

from __future__ import annotations

import json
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


@dataclass(frozen=True)
class ReviewUndoResult:
    batch_id: int
    reviewed_on: str
    card_ids: tuple[int, ...]

    @property
    def restored_count(self) -> int:
        return len(self.card_ids)

    def to_dict(self) -> dict:
        return {
            "batch_id": self.batch_id,
            "reviewed_on": self.reviewed_on,
            "card_ids": list(self.card_ids),
            "restored_count": self.restored_count,
        }


def _schedule_snapshot(state: ScheduleState, mastery: int) -> dict[str, object]:
    return {
        "ease_factor": state.ease_factor,
        "interval_days": state.interval_days,
        "repetitions": state.repetitions,
        "lapses": state.lapses,
        "streak": state.streak,
        "due_date": state.due_date,
        "last_review_date": state.last_review_date,
        "last_grade": state.last_grade.value if state.last_grade else None,
        "last_quality": state.last_quality,
        "mastered": bool(state.mastered),
        "total_reviews": state.total_reviews,
        "mastery": int(mastery),
    }


def _schedule_matches(row: sqlite3.Row, snapshot: dict[str, object]) -> bool:
    last_grade = row["last_grade"]
    last_quality = row["last_quality"]
    expected_quality = snapshot["last_quality"]
    return (
        abs(float(row["ease_factor"]) - float(snapshot["ease_factor"])) < 1e-9
        and int(row["interval_days"]) == int(snapshot["interval_days"])
        and int(row["repetitions"]) == int(snapshot["repetitions"])
        and int(row["lapses"]) == int(snapshot["lapses"])
        and int(row["streak"]) == int(snapshot["streak"])
        and row["due_date"] == snapshot["due_date"]
        and row["last_review_date"] == snapshot["last_review_date"]
        and last_grade == snapshot["last_grade"]
        and (None if last_quality is None else int(last_quality))
        == (None if expected_quality is None else int(expected_quality))
        and bool(row["mastered"]) == bool(snapshot["mastered"])
        and int(row["total_reviews"]) == int(snapshot["total_reviews"])
    )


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
    cursor = conn.execute(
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
    review_id = int(cursor.lastrowid)
    outcome = ReviewOutcome(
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
    return outcome, review_id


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
        outcome, _ = _apply_one(conn, card, parsed_grade, reviewed_iso, cfg, paper_id)
        return outcome


def grade_batch(
    conn,
    entries: Iterable[tuple[int, str | Grade]],
    reviewed_on: str | date,
    *,
    paper_id: int | None = None,
    cfg: SchedulerConfig | None = None,
    track_batch: bool = True,
) -> list[ReviewOutcome]:
    """批量录入对/错（同一批同一日期）。

    事务语义：任一条目非法（卡片不存在、已归档、重复、结果非法）则整批不生效。
    track_batch=False 时不写入 review_batches（用于示例数据的历史复习记录，避免被“撤销上次提交”误回退）。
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
        card_ids = [card.id for card in cards]
        before_schedules = get_schedules(conn, card_ids) if track_batch else {}
        results = [
            _apply_one(conn, card, grade, reviewed_iso, cfg, paper_id)
            for card, (_, grade) in zip(cards, parsed)
        ]
        outcomes = [outcome for outcome, _ in results]
        if track_batch:
            after_schedules = get_schedules(conn, card_ids)
            entries: list[dict[str, object]] = []
            for card, (outcome, review_id) in zip(cards, results):
                entries.append(
                    {
                        "card_id": card.id,
                        "review_id": review_id,
                        "before": _schedule_snapshot(before_schedules[card.id], card.mastery),
                        "after": _schedule_snapshot(after_schedules[card.id], outcome.mastery_after),
                    }
                )
            now = utc_now()
            conn.execute(
                """
                INSERT INTO review_batches(reviewed_on, paper_id, entry_count, created_at, snapshot)
                VALUES(?, ?, ?, ?, ?)
                """,
                (
                    reviewed_iso,
                    paper_id,
                    len(outcomes),
                    now,
                    json.dumps({"entries": entries}, ensure_ascii=False),
                ),
            )
        return outcomes


def get_last_review_batch(conn) -> dict | None:
    """最近一次提交的批量录入批次摘要；若该批已撤销或从未提交则返回 None。"""
    row = conn.execute(
        """
        SELECT id, reviewed_on, paper_id, entry_count, created_at, undone_at
        FROM review_batches ORDER BY id DESC LIMIT 1
        """
    ).fetchone()
    if row is None or row["undone_at"] is not None:
        return None
    return {
        "id": int(row["id"]),
        "reviewed_on": row["reviewed_on"],
        "paper_id": row["paper_id"],
        "entry_count": int(row["entry_count"]),
        "created_at": row["created_at"],
    }


def undo_last_grade_batch(conn) -> ReviewUndoResult:
    """撤销最近一次批量录入提交：删除该批 reviews 并恢复卡片调度状态。

    仅允许对“最新一批且尚未撤销”的提交操作；若期间卡片被再次复习、归档或状态被其他操作改动，
    拒绝撤销并保持全部数据不变。
    """
    with conn:
        row = conn.execute(
            "SELECT id, reviewed_on, entry_count, undone_at, snapshot FROM review_batches ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row is None:
            raise ValueError("没有可撤销的批量录入记录")
        if row["undone_at"] is not None:
            raise ValueError("最近一次批量录入已经撤销，不能重复撤销")
        batch_id = int(row["id"])
        snapshot = json.loads(row["snapshot"])
        entries = snapshot.get("entries") or []
        if not entries:
            raise ValueError(f"批量录入批次 #{batch_id} 缺少可恢复的状态快照")

        # 先整体校验，再在同一事务内删除复习记录并恢复状态
        card_ids: list[int] = []
        for entry in entries:
            card_id = int(entry["card_id"])
            review_id = int(entry["review_id"])
            card_ids.append(card_id)
            card_row = conn.execute("SELECT status, mastery FROM cards WHERE id = ?", (card_id,)).fetchone()
            if card_row is None:
                raise ValueError(f"卡片 #{card_id} 不存在，无法撤销该批录入")
            if card_row["status"] != "active":
                raise ValueError(f"卡片 #{card_id} 已归档，不能撤销该批录入")
            review_row = conn.execute(
                "SELECT 1 FROM reviews WHERE id = ? AND card_id = ?", (review_id, card_id)
            ).fetchone()
            if review_row is None:
                raise ValueError(f"卡片 #{card_id} 的复习记录已变化，无法撤销该批录入")
            newer = conn.execute(
                "SELECT 1 FROM reviews WHERE card_id = ? AND id > ? LIMIT 1", (card_id, review_id)
            ).fetchone()
            if newer is not None:
                raise ValueError(f"卡片 #{card_id} 已有更新的复习记录，不能撤销该批录入")
            sched_row = conn.execute("SELECT * FROM schedules WHERE card_id = ?", (card_id,)).fetchone()
            if sched_row is None:
                raise ValueError(f"卡片 #{card_id} 缺少调度状态，无法撤销该批录入")
            after = entry["after"]
            if int(card_row["mastery"]) != int(after["mastery"]) or not _schedule_matches(sched_row, after):
                raise ValueError(f"卡片 #{card_id} 的调度状态与提交时不一致，不能撤销该批录入")

        now = utc_now()
        for entry in entries:
            card_id = int(entry["card_id"])
            review_id = int(entry["review_id"])
            before = entry["before"]
            conn.execute("DELETE FROM reviews WHERE id = ? AND card_id = ?", (review_id, card_id))
            conn.execute(
                """
                UPDATE schedules
                SET ease_factor = ?, interval_days = ?, repetitions = ?, lapses = ?, streak = ?,
                    due_date = ?, last_review_date = ?, last_grade = ?, last_quality = ?,
                    mastered = ?, total_reviews = ?, updated_at = ?
                WHERE card_id = ?
                """,
                (
                    float(before["ease_factor"]),
                    int(before["interval_days"]),
                    int(before["repetitions"]),
                    int(before["lapses"]),
                    int(before["streak"]),
                    before["due_date"],
                    before["last_review_date"],
                    before["last_grade"],
                    before["last_quality"],
                    1 if before["mastered"] else 0,
                    int(before["total_reviews"]),
                    now,
                    card_id,
                ),
            )
            conn.execute(
                "UPDATE cards SET mastery = ?, updated_at = ? WHERE id = ?",
                (int(before["mastery"]), now, card_id),
            )
        conn.execute("UPDATE review_batches SET undone_at = ? WHERE id = ?", (now, batch_id))
        return ReviewUndoResult(
            batch_id=batch_id, reviewed_on=row["reviewed_on"], card_ids=tuple(card_ids)
        )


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
