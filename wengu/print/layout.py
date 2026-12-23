"""组卷计划（D 角色）：从到期队列中选卡，生成共性卷/个人差异卷的题目顺序。

选卡规则（确定性，便于回归测试）：
1. 到期卡（due_date <= 组卷日）优先；
2. 未掌握卡优先于已掌握卡；到期卡内部按 scheduler.compute_priority 降序，
   tie-break：due_date 升序、card_id 升序；
3. 已掌握卡即使到期，每卷最多占 1/5 名额（避免已掌握题被过度安排）；
4. 到期卡不足时，用“最近将要到期”的未掌握卡提前复习补位；仍不足则卷面题量少于请求题量，
   不拿已掌握卡凑数。
"""

from __future__ import annotations

from dataclasses import dataclass

from ..cards.repository import get_class, get_student, list_cards
from ..db import normalize_iso_date, parse_iso_date
from ..models import Card, PaperKind
from ..scheduler.service import compute_priority, get_schedules
from ..scheduler.sm2 import is_due, overdue_days

REASON_DUE = "到期"
REASON_EARLY = "提前复习"


@dataclass(frozen=True)
class PlannedItem:
    position: int
    card: Card
    due_date: str
    overdue_days: int
    priority: float
    mastered: bool
    reason: str


@dataclass(frozen=True)
class PaperPlan:
    class_id: int
    class_name: str
    kind: PaperKind
    student_id: int | None
    student_name: str | None
    paper_date: str
    title: str
    items: tuple[PlannedItem, ...]
    requested_size: int

    @property
    def card_ids(self) -> tuple[int, ...]:
        return tuple(item.card.id for item in self.items)

    @property
    def due_count(self) -> int:
        return sum(1 for item in self.items if item.reason == REASON_DUE)

    @property
    def early_count(self) -> int:
        return sum(1 for item in self.items if item.reason == REASON_EARLY)


@dataclass(frozen=True)
class _Candidate:
    card: Card
    due_date: str
    overdue: int
    priority: float
    mastered: bool
    due: bool


def _plan_paper(
    conn,
    *,
    class_id: int,
    kind: PaperKind,
    student_id: int | None,
    student_name: str | None,
    paper_date: str,
    size: int,
    cards: list[Card],
) -> PaperPlan:
    if not isinstance(size, int) or size < 1:
        raise ValueError("题量必须是正整数")
    paper_date_iso = normalize_iso_date(paper_date, "paper_date")
    as_of = parse_iso_date(paper_date_iso)
    class_name = get_class(conn, class_id).name

    candidates: list[_Candidate] = []
    states = get_schedules(conn, [card.id for card in cards])
    for card in cards:
        state = states.get(card.id)
        if state is None:
            raise ValueError(f"卡片 #{card.id} 缺少调度状态")
        due = is_due(state, as_of)
        overdue = overdue_days(state, as_of)
        priority = compute_priority(card, state, overdue if due else 0)
        candidates.append(
            _Candidate(
                card=card,
                due_date=state.due_date,
                overdue=overdue if due else 0,
                priority=priority,
                mastered=state.mastered,
                due=due,
            )
        )
    if not candidates:
        scope_label = "班级共性错题" if kind is PaperKind.COMMON else f"{student_name} 的个人错题"
        raise ValueError(f"当前没有可用的{scope_label}，无法组卷")

    due_unmastered = sorted(
        (c for c in candidates if c.due and not c.mastered),
        key=lambda c: (-c.priority, c.due_date, c.card.id),
    )
    due_mastered = sorted(
        (c for c in candidates if c.due and c.mastered),
        key=lambda c: (-c.priority, c.due_date, c.card.id),
    )
    upcoming_unmastered = sorted(
        (c for c in candidates if not c.due and not c.mastered),
        key=lambda c: (c.due_date, -c.priority, c.card.id),
    )

    selected: list[tuple[_Candidate, str]] = []
    selected_ids: set[int] = set()
    for candidate in due_unmastered:
        if len(selected) >= size:
            break
        selected.append((candidate, REASON_DUE))
        selected_ids.add(candidate.card.id)

    max_mastered = max(1, size // 5)
    mastered_taken = 0
    for candidate in due_mastered:
        if len(selected) >= size or mastered_taken >= max_mastered:
            break
        selected.append((candidate, REASON_DUE))
        selected_ids.add(candidate.card.id)
        mastered_taken += 1

    for candidate in upcoming_unmastered:
        if len(selected) >= size:
            break
        if candidate.card.id in selected_ids:
            continue
        selected.append((candidate, REASON_EARLY))
        selected_ids.add(candidate.card.id)

    # 题目顺序：到期在前（按优先级），提前补位在后；保持选择阶段顺序即可，题号连续
    items = tuple(
        PlannedItem(
            position=index,
            card=candidate.card,
            due_date=candidate.due_date,
            overdue_days=candidate.overdue,
            priority=candidate.priority,
            mastered=candidate.mastered,
            reason=reason,
        )
        for index, (candidate, reason) in enumerate(selected, start=1)
    )
    if kind is PaperKind.COMMON:
        title = f"{class_name} · 共性错题复习卷"
    else:
        title = f"{class_name} · {student_name} 个人差异卷"
    return PaperPlan(
        class_id=int(class_id),
        class_name=class_name,
        kind=kind,
        student_id=int(student_id) if student_id is not None else None,
        student_name=student_name,
        paper_date=paper_date_iso,
        title=title,
        items=items,
        requested_size=size,
    )


def plan_common_paper(conn, *, class_id: int, paper_date: str, size: int = 12) -> PaperPlan:
    """生成班级共性错题卷的组卷计划。"""
    cards = list_cards(conn, class_id=class_id, scope="common", status="active")
    return _plan_paper(
        conn,
        class_id=class_id,
        kind=PaperKind.COMMON,
        student_id=None,
        student_name=None,
        paper_date=paper_date,
        size=size,
        cards=cards,
    )


def plan_personal_paper(
    conn, *, class_id: int, student_id: int, paper_date: str, size: int = 12
) -> PaperPlan:
    """生成某学生个人差异卷的组卷计划。"""
    student = get_student(conn, student_id)
    if student.class_id != int(class_id):
        raise ValueError("所选学生不属于该班级")
    cards = list_cards(conn, class_id=class_id, scope="personal", student_id=student_id, status="active")
    return _plan_paper(
        conn,
        class_id=class_id,
        kind=PaperKind.PERSONAL,
        student_id=student_id,
        student_name=student.name,
        paper_date=paper_date,
        size=size,
        cards=cards,
    )
