"""学期调度仿真（C 角色验收）：模拟一学期每周组卷下的复习节奏。

仿真不是“真实学生实验”，而是用确定性规则模拟四类典型答题模式，验证调度器的三条性质：
1. 连续答错时，复现间隔不放大、EF 单调下降（难题高频复现）；
2. 已掌握题不会被过度安排（间隔不短于 mastered_interval，学期内复习次数显著少于困难题）；
3. 同输入同输出（两次运行事件摘要完全一致）。

运行：``python -m wengu simulate`` 或 pytest 中的 test_simulation.py。
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import asdict, dataclass
from datetime import date, timedelta

from ..config import SchedulerConfig
from ..models import Grade
from .sm2 import ScheduleState, apply_review, initial_state

PATTERNS: tuple[str, ...] = ("always_wrong", "forgetful", "late_learner", "steady", "always_right")
FORGETFUL_SEQUENCE: tuple[Grade, ...] = (
    Grade.CORRECT,
    Grade.CORRECT,
    Grade.INCORRECT,
    Grade.INCORRECT,
)


@dataclass(frozen=True)
class SimEvent:
    week: int
    date: str
    card_id: int
    pattern: str
    review_number: int
    grade: Grade
    interval_before: int
    interval_after: int
    ef_before: float
    ef_after: float
    due_after: str
    streak_after: int
    lapses_after: int
    mastered_after: bool


@dataclass(frozen=True)
class SimulationResult:
    weeks: int
    start_date: str
    cards_per_pattern: int
    events: tuple[SimEvent, ...]
    summary: dict

    def digest(self) -> str:
        payload = json.dumps(
            [{**asdict(event), "grade": event.grade.value} for event in self.events], ensure_ascii=False
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict:
        return {
            "weeks": self.weeks,
            "start_date": self.start_date,
            "cards_per_pattern": self.cards_per_pattern,
            "event_count": len(self.events),
            "digest": self.digest(),
            "summary": self.summary,
        }


def _grade_for(pattern: str, review_number: int, rng: random.Random) -> Grade:
    if pattern == "always_wrong":
        return Grade.INCORRECT
    if pattern == "always_right":
        return Grade.CORRECT
    if pattern == "forgetful":
        return FORGETFUL_SEQUENCE[review_number % len(FORGETFUL_SEQUENCE)]
    if pattern == "late_learner":
        return Grade.INCORRECT if review_number < 3 else Grade.CORRECT
    if pattern == "steady":
        return Grade.CORRECT if rng.random() < 0.75 else Grade.INCORRECT
    raise ValueError(f"未知仿真模式：{pattern}")


def run_semester_simulation(
    *,
    weeks: int = 16,
    cards_per_pattern: int = 8,
    seed: int = 20261225,
    start_date: str = "2026-09-04",
    cfg: SchedulerConfig | None = None,
) -> SimulationResult:
    """从 start_date 起每周同一天组卷一次，仅到期卡片进入当周卷并录入结果。"""
    cfg = cfg or SchedulerConfig()
    start = date.fromisoformat(start_date)
    events: list[SimEvent] = []
    states: dict[int, ScheduleState] = {}
    card_pattern: dict[int, str] = {}
    next_card_id = 1

    for pattern_index, pattern in enumerate(PATTERNS):
        for index in range(cards_per_pattern):
            card_id = next_card_id
            next_card_id += 1
            states[card_id] = initial_state(card_id, start, cfg)
            card_pattern[card_id] = pattern

    review_rngs: dict[int, random.Random] = {
        card_id: random.Random(seed * 100003 + card_id) for card_id in states
    }
    review_counts: dict[int, int] = {card_id: 0 for card_id in states}

    for week in range(weeks):
        week_date = start + timedelta(days=7 * week)
        week_iso = week_date.isoformat()
        for card_id in sorted(states):
            state = states[card_id]
            if state.due_date > week_iso:
                continue  # 未到期：不出现在本周复习卷上
            pattern = card_pattern[card_id]
            review_number = review_counts[card_id]
            grade = _grade_for(pattern, review_number, review_rngs[card_id])
            new_state = apply_review(state, grade, week_date, cfg)
            events.append(
                SimEvent(
                    week=week,
                    date=week_iso,
                    card_id=card_id,
                    pattern=pattern,
                    review_number=review_number + 1,
                    grade=grade,
                    interval_before=state.interval_days,
                    interval_after=new_state.interval_days,
                    ef_before=state.ease_factor,
                    ef_after=new_state.ease_factor,
                    due_after=new_state.due_date,
                    streak_after=new_state.streak,
                    lapses_after=new_state.lapses,
                    mastered_after=new_state.mastered,
                )
            )
            states[card_id] = new_state
            review_counts[card_id] = review_number + 1

    summary = _summarize(weeks, start.isoformat(), cards_per_pattern, events, states, cfg)
    return SimulationResult(
        weeks=weeks,
        start_date=start.isoformat(),
        cards_per_pattern=cards_per_pattern,
        events=tuple(events),
        summary=summary,
    )


def _summarize(
    weeks: int,
    start_date: str,
    cards_per_pattern: int,
    events: list[SimEvent],
    states: dict[int, ScheduleState],
    cfg: SchedulerConfig,
) -> dict:
    patterns: dict[str, dict] = {}
    for pattern in PATTERNS:
        pattern_events = [e for e in events if e.pattern == pattern]
        pattern_cards = [s for cid, s in states.items() if (cid - 1) // cards_per_pattern == PATTERNS.index(pattern)]
        total_reviews = len(pattern_events)
        mastered_cards = [s for s in pattern_cards if s.mastered]
        final_intervals = [s.interval_days for s in pattern_cards]
        patterns[pattern] = {
            "cards": len(pattern_cards),
            "total_reviews": total_reviews,
            "avg_reviews_per_card": round(total_reviews / max(len(pattern_cards), 1), 2),
            "mastered_cards": len(mastered_cards),
            "avg_final_interval_days": round(sum(final_intervals) / max(len(final_intervals), 1), 2),
            "min_final_interval_days": min(final_intervals) if final_intervals else None,
            "max_final_interval_days": max(final_intervals) if final_intervals else None,
            "min_final_ef": round(min((s.ease_factor for s in pattern_cards), default=0.0), 2),
            "mastered_avg_interval_days": (
                round(sum(s.interval_days for s in mastered_cards) / len(mastered_cards), 2)
                if mastered_cards
                else None
            ),
        }

    # 性质检查
    interval_bound_violations = sum(
        1 for e in events if not 1 <= e.interval_after <= cfg.max_interval
    )
    tightening_violations = 0
    tightening_checks = 0
    last_by_card: dict[int, SimEvent] = {}
    for event in events:
        previous = last_by_card.get(event.card_id)
        if event.grade is Grade.INCORRECT and previous is not None:
            tightening_checks += 1
            if event.interval_after > previous.interval_after or event.ef_after > previous.ef_after + 1e-9:
                tightening_violations += 1
        last_by_card[event.card_id] = event

    mastered_floor_violations = sum(
        1 for e in events if e.mastered_after and e.interval_after < cfg.mastered_interval
    )
    mastered_under_scheduled = (
        patterns["always_right"]["avg_reviews_per_card"] < patterns["always_wrong"]["avg_reviews_per_card"]
    )

    return {
        "patterns": patterns,
        "checks": {
            "interval_bounds_ok": interval_bound_violations == 0,
            "interval_bound_violations": interval_bound_violations,
            "tightening_checks": tightening_checks,
            "tightening_violations": tightening_violations,
            "tightening_ok": tightening_violations == 0 and tightening_checks > 0,
            "mastered_floor_violations": mastered_floor_violations,
            "mastered_interval_floor_ok": mastered_floor_violations == 0,
            "mastered_under_scheduled": mastered_under_scheduled,
        },
        "config": asdict(cfg),
        "weeks": weeks,
        "start_date": start_date,
        "cards_per_pattern": cards_per_pattern,
    }
