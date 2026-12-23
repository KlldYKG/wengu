"""SM-2 教学化改造引擎（纯函数、完全确定）。

原始 SM-2（SuperMemo-2）:
    答对（q>=3）: 第 1 次间隔 1 天、第 2 次 6 天，其后 interval = round(上次间隔 × EF)
    答错（q<3）: repetitions 归零，重新学习
    EF' = EF + (0.1 - (5-q)·(0.08 + (5-q)·0.02))，EF 下限 1.3

本项目的教学化改造（V1）:
    1. 教师只录入“答对/答错”，分别映射到 q=4 / q=2（降低批量录入成本）；
    2. 前两次答对间隔改为 1 天、3 天，贴合“每周一张复习卷”的课堂节奏；
    3. 间隔上限 42 天，避免排到学期之外；
    4. 连续答对 mastered_streak 次视为“已掌握”，间隔至少 28 天（已掌握题不被过度安排）；
    5. 答错即回到 1 天后再见，且 EF 下降（难题在后续复习中更快复现）；
    6. 掌握度 0~100 为由 streak、EF、lapses 决定的确定性函数。

本模块不读系统时间、不访问数据库：同一输入必然得到同一输出。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta

from ..config import SchedulerConfig
from ..db import parse_iso_date
from ..models import Grade, parse_grade


@dataclass(frozen=True)
class ScheduleState:
    """一张卡片的调度状态（与 SQLite schedules 表一一对应）。"""

    card_id: int | None
    ease_factor: float
    interval_days: int
    repetitions: int
    lapses: int
    streak: int
    due_date: str
    last_review_date: str | None = None
    last_grade: Grade | None = None
    last_quality: int | None = None
    mastered: bool = False
    total_reviews: int = 0


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def initial_state(
    card_id: int | None,
    start_date: str | date,
    cfg: SchedulerConfig | None = None,
) -> ScheduleState:
    """新错题的初始调度状态：当天到期（进入下一张复习卷候选）。"""
    cfg = cfg or SchedulerConfig()
    start_iso = parse_iso_date(start_date, "start_date").isoformat()
    return ScheduleState(
        card_id=card_id,
        ease_factor=cfg.initial_ef,
        interval_days=0,
        repetitions=0,
        lapses=0,
        streak=0,
        due_date=start_iso,
        mastered=False,
        total_reviews=0,
    )


def compute_mastery(state: ScheduleState, cfg: SchedulerConfig | None = None) -> int:
    """掌握度 0~100（确定性公式）。

    mastery = 100 × clamp(0.6·min(streak/4,1) + 0.4·(EF-1.3)/(2.8-1.3) - 0.08·lapses, 0, 1)
    从未复习的新卡为 0；已掌握卡下限 85 分。
    """
    cfg = cfg or SchedulerConfig()
    if state.total_reviews == 0:
        return 0
    ef_span = max(cfg.max_ef - cfg.min_ef, 1e-9)
    ef_norm = _clamp((state.ease_factor - cfg.min_ef) / ef_span, 0.0, 1.0)
    streak_norm = min(state.streak / max(cfg.mastered_streak, 1), 1.0)
    lapse_penalty = min(state.lapses * 0.08, 0.40)
    raw = 0.60 * streak_norm + 0.40 * ef_norm - lapse_penalty
    score = int(round(100 * _clamp(raw, 0.0, 1.0)))
    if state.mastered:
        score = max(score, 85)
    return max(0, min(100, score))


def apply_review(
    state: ScheduleState,
    grade: str | Grade,
    review_date: str | date,
    cfg: SchedulerConfig | None = None,
) -> ScheduleState:
    """根据一次“答对/答错”计算新的调度状态（不修改原状态）。"""
    cfg = cfg or SchedulerConfig()
    parsed_grade = parse_grade(grade)
    reviewed = parse_iso_date(review_date, "review_date")
    quality = cfg.quality_correct if parsed_grade is Grade.CORRECT else cfg.quality_incorrect

    # SM-2 难度因子更新（q=4 时不变；q=2 时 -0.32）
    delta = 0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02)
    ease_factor = round(_clamp(state.ease_factor + delta, cfg.min_ef, cfg.max_ef), 4)

    if parsed_grade is Grade.CORRECT:
        if state.repetitions == 0:
            interval = cfg.first_interval
        elif state.repetitions == 1:
            interval = cfg.second_interval
        else:
            interval = int(round(max(state.interval_days, 1) * ease_factor))
        streak = state.streak + 1
        repetitions = state.repetitions + 1
        lapses = state.lapses
        mastered = state.mastered or streak >= cfg.mastered_streak
        if mastered:
            interval = max(interval, cfg.mastered_interval)
    else:
        # 答错：回到最短间隔，连续答错时 EF 持续下降（但不低于 1.3），间隔不放大
        interval = cfg.lapse_interval
        streak = 0
        repetitions = 0
        lapses = state.lapses + 1
        mastered = False

    interval = int(min(max(interval, 1), cfg.max_interval))
    due = reviewed + timedelta(days=interval)
    new_state = ScheduleState(
        card_id=state.card_id,
        ease_factor=ease_factor,
        interval_days=interval,
        repetitions=repetitions,
        lapses=lapses,
        streak=streak,
        due_date=due.isoformat(),
        last_review_date=reviewed.isoformat(),
        last_grade=parsed_grade,
        last_quality=quality,
        mastered=mastered,
        total_reviews=state.total_reviews + 1,
    )
    # mastery 由调用方写入 cards 表；此处不存入 ScheduleState（保持状态最小化）
    return new_state


def is_due(state: ScheduleState, as_of: str | date) -> bool:
    """到期判定：due_date <= as_of。"""
    as_of_iso = parse_iso_date(as_of, "as_of").isoformat()
    return state.due_date <= as_of_iso


def overdue_days(state: ScheduleState, as_of: str | date) -> int:
    as_of_date = parse_iso_date(as_of, "as_of")
    due_date = parse_iso_date(state.due_date, "due_date")
    return max((as_of_date - due_date).days, 0)


def with_card_id(state: ScheduleState, card_id: int | None) -> ScheduleState:
    return replace(state, card_id=card_id)
