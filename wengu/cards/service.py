"""校对队列业务（B 角色）：OCR 草稿 → 人工校对 → 正式错题卡片。"""

from __future__ import annotations

from collections.abc import Sequence

from ..config import SchedulerConfig
from ..db import normalize_iso_date, today_iso, utc_now
from ..models import Cause, Draft, DraftStatus
from .repository import create_card, get_card, get_draft, get_last_confirmed_draft


def confirm_draft(
    conn,
    draft_id: int,
    *,
    stem: str,
    answer: str = "",
    analysis: str = "",
    cause: str | Cause,
    knowledge_point_ids: Sequence[int] = (),
    difficulty: int = 3,
    student_id: int | None = None,
    reviewed_on: str | None = None,
    cfg: SchedulerConfig | None = None,
) -> int:
    """教师确认一条 OCR 草稿：原子地创建卡片并将草稿标记为已确认。返回卡片 id。"""
    with conn:
        draft = get_draft(conn, draft_id)
        if draft.status is not DraftStatus.PENDING:
            raise ValueError(f"草稿 #{draft_id} 当前状态为 {draft.status.value}，不能重复校对")
        entry_date = normalize_iso_date(reviewed_on, "reviewed_on") if reviewed_on else today_iso()
        card_id = create_card(
            conn,
            class_id=draft.class_id,
            stem=stem,
            answer=answer,
            analysis=analysis,
            cause=cause,
            knowledge_point_ids=knowledge_point_ids,
            difficulty=difficulty,
            student_id=student_id,
            created_on=entry_date,
            source_draft_id=draft.id,
            cfg=cfg,
        )
        conn.execute(
            "UPDATE ocr_drafts SET status = 'confirmed', confirmed_card_id = ?, reviewed_at = ? WHERE id = ?",
            (card_id, utc_now(), draft.id),
        )
    return card_id


def reject_draft(conn, draft_id: int) -> None:
    """忽略一条无法辨认或重复的草稿（保留记录，不删除）。"""
    with conn:
        draft = get_draft(conn, draft_id)
        if draft.status is not DraftStatus.PENDING:
            raise ValueError(f"草稿 #{draft_id} 当前状态为 {draft.status.value}，不能忽略")
        conn.execute(
            "UPDATE ocr_drafts SET status = 'rejected', reviewed_at = ? WHERE id = ?",
            (utc_now(), draft.id),
        )


def undo_confirm_draft(conn, draft_id: int) -> int:
    """撤销一次已确认的校对：草稿恢复待校对并删除刚创建的卡片。返回被删除的卡片 id。

    为避免破坏历史，仅当卡片仍为 active、尚无复习记录且未被任何试卷引用时才允许撤销。
    """
    with conn:
        draft = get_draft(conn, draft_id)
        if draft.status is not DraftStatus.CONFIRMED or draft.confirmed_card_id is None:
            raise ValueError(f"草稿 #{draft_id} 不是已确认状态，无法撤销")
        card_id = int(draft.confirmed_card_id)
        card = get_card(conn, card_id)
        if card.source_draft_id != draft.id:
            raise ValueError(f"卡片 #{card_id} 与草稿 #{draft_id} 的来源记录不一致，已拒绝撤销")
        if card.status != "active":
            raise ValueError(f"卡片 #{card_id} 已归档，不能撤销")
        review_count = conn.execute(
            "SELECT COUNT(*) AS c FROM reviews WHERE card_id = ?", (card_id,)
        ).fetchone()["c"]
        if int(review_count) > 0:
            raise ValueError(f"卡片 #{card_id} 已有复习记录，不能撤销（若不再使用请归档）")
        paper_count = conn.execute(
            "SELECT COUNT(*) AS c FROM paper_items WHERE card_id = ?", (card_id,)
        ).fetchone()["c"]
        if int(paper_count) > 0:
            raise ValueError(f"卡片 #{card_id} 已用于组卷，不能撤销（若不再使用请归档）")
        conn.execute(
            "UPDATE ocr_drafts SET status = 'pending', confirmed_card_id = NULL, reviewed_at = NULL WHERE id = ?",
            (draft.id,),
        )
        conn.execute("DELETE FROM cards WHERE id = ?", (card_id,))
    return card_id


def undo_last_confirm(conn, *, class_id: int | None = None) -> tuple[int, int]:
    """撤销最近一次确认入库，返回 (draft_id, card_id)。"""
    draft = get_last_confirmed_draft(conn, class_id=class_id)
    if draft is None:
        raise ValueError("没有可撤销的确认记录")
    card_id = undo_confirm_draft(conn, draft.id)
    return draft.id, card_id


def get_pending_draft_count(conn) -> int:
    row = conn.execute("SELECT COUNT(*) AS c FROM ocr_drafts WHERE status = 'pending'").fetchone()
    return int(row["c"])


def next_pending_draft(conn, after_id: int | None = None) -> Draft | None:
    """按 id 顺序取下一条待校对草稿，供 Web 界面自动跳转。"""
    if after_id is None:
        row = conn.execute(
            "SELECT id FROM ocr_drafts WHERE status = 'pending' ORDER BY id LIMIT 1"
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT id FROM ocr_drafts WHERE status = 'pending' AND id > ? ORDER BY id LIMIT 1",
            (int(after_id),),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT id FROM ocr_drafts WHERE status = 'pending' ORDER BY id LIMIT 1"
            ).fetchone()
    return get_draft(conn, int(row["id"])) if row else None
