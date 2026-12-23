"""SM-2 教学化改造纯函数测试。"""

from __future__ import annotations

from datetime import date

import pytest

from wengu.config import SchedulerConfig
from wengu.models import Grade
from wengu.scheduler.sm2 import (
    ScheduleState,
    apply_review,
    compute_mastery,
    initial_state,
    is_due,
    overdue_days,
)


def _run_sequence(grades: list[str], start: str = "2026-01-01", cfg: SchedulerConfig | None = None):
    """每次都在 due_date 当天复习，返回 [初始状态, 第 1 次后, 第 2 次后, ...]。"""
    cfg = cfg or SchedulerConfig()
    state = initial_state(1, start, cfg)
    states = [state]
    review_date = start
    for grade in grades:
        state = apply_review(state, grade, review_date, cfg)
        states.append(state)
        review_date = state.due_date
    return states


def test_initial_state_is_due_on_entry_day():
    state = initial_state(7, "2026-12-25")
    assert state.card_id == 7
    assert state.ease_factor == 2.5
    assert state.interval_days == 0
    assert state.repetitions == 0
    assert state.due_date == "2026-12-25"
    assert state.mastered is False
    assert state.total_reviews == 0
    assert compute_mastery(state) == 0
    assert is_due(state, "2026-12-25") is True
    assert is_due(state, "2026-12-24") is False
    assert overdue_days(state, "2026-12-28") == 3


def test_correct_answers_follow_teaching_oriented_schedule():
    state = initial_state(1, "2026-01-01")
    # 第 1 次答对：1 天后
    s1 = apply_review(state, Grade.CORRECT, "2026-01-01")
    assert (s1.repetitions, s1.interval_days, s1.due_date) == (1, 1, "2026-01-02")
    assert s1.ease_factor == 2.5 and s1.last_quality == 4 and s1.last_grade is Grade.CORRECT
    # 第 2 次答对：3 天后（教学化改造，替代原版 6 天）
    s2 = apply_review(s1, Grade.CORRECT, "2026-01-02")
    assert (s2.repetitions, s2.interval_days, s2.due_date) == (2, 3, "2026-01-05")
    # 第 3 次答对：round(3 × 2.5) = 8 天后
    s3 = apply_review(s2, Grade.CORRECT, "2026-01-05")
    assert (s3.repetitions, s3.interval_days, s3.due_date) == (3, 8, "2026-01-13")
    assert s3.mastered is False
    # 第 4 次答对：连续答对 4 次 → 视为已掌握，间隔至少 28 天
    s4 = apply_review(s3, Grade.CORRECT, "2026-01-13")
    assert s4.repetitions == 4
    assert s4.streak == 4
    assert s4.mastered is True
    assert s4.interval_days == 28
    assert s4.due_date == "2026-02-10"
    assert compute_mastery(s4) >= 85
    # 第 5 次答对：触及 42 天上限，不会无限拉长
    s5 = apply_review(s4, Grade.CORRECT, "2026-02-10")
    assert s5.interval_days == 42
    assert s5.due_date == "2026-03-24"
    s6 = apply_review(s5, Grade.CORRECT, "2026-03-24")
    assert s6.interval_days == 42
    assert s6.ease_factor <= 2.8


def test_incorrect_answer_resets_and_repeated_errors_tighten():
    state = initial_state(1, "2026-01-01")
    for review_date in ("2026-01-01", "2026-01-02", "2026-01-05", "2026-01-13"):
        state = apply_review(state, "correct", review_date)
    assert state.mastered is True and state.interval_days == 28
    mastered_mastery = compute_mastery(state)

    # 一次答错：立即回到 1 天后复现，EF 下降，已掌握状态失效
    s = apply_review(state, Grade.INCORRECT, "2026-02-10")
    assert s.interval_days == 1
    assert s.repetitions == 0 and s.streak == 0 and s.lapses == 1
    assert s.mastered is False
    assert s.due_date == "2026-02-11"
    assert s.ease_factor == pytest.approx(2.18)
    assert s.last_quality == 2
    assert compute_mastery(s) < mastered_mastery

    # 连续答错：间隔不再放大，EF 单调不增且有 1.3 下限
    previous_ef = s.ease_factor
    previous_interval = s.interval_days
    day = date(2026, 2, 11)
    for _ in range(6):
        s = apply_review(s, Grade.INCORRECT, day)
        assert s.interval_days == 1
        assert s.interval_days <= previous_interval
        assert s.ease_factor <= previous_ef
        assert s.mastered is False
        previous_ef, previous_interval = s.ease_factor, s.interval_days
        day = date.fromisoformat(s.due_date)
    assert s.ease_factor == pytest.approx(1.3)
    assert s.lapses == 7


def test_ease_factor_upper_bound_and_config_override():
    cfg = SchedulerConfig(initial_ef=2.7, max_ef=2.8, quality_correct=5)
    state = initial_state(1, "2026-01-01", cfg)
    # 自定义质量分 q=5 时 EF +0.1，但不超过 max_ef=2.8
    s = apply_review(state, "correct", "2026-01-01", cfg)
    assert s.ease_factor == pytest.approx(2.8)
    # 自定义初始间隔生效
    cfg2 = SchedulerConfig(first_interval=2, second_interval=4)
    s1 = apply_review(initial_state(1, "2026-01-01", cfg2), "correct", "2026-01-01", cfg2)
    assert s1.interval_days == 2
    s2 = apply_review(s1, "correct", "2026-01-03", cfg2)
    assert s2.interval_days == 4


def test_mastery_is_deterministic_and_bounded():
    state = initial_state(1, "2026-01-01")
    scores = []
    day = "2026-01-01"
    for _ in range(5):
        state = apply_review(state, "correct", day)
        day = state.due_date
        scores.append(compute_mastery(state))
    assert scores == sorted(scores)
    assert all(0 <= score <= 100 for score in scores)
    assert scores[-1] >= 85
    # 相同状态两次计算结果相同
    assert compute_mastery(state) == compute_mastery(state)


def test_apply_review_is_pure_and_deterministic():
    state = initial_state(3, "2026-03-01")
    snapshot = (state.ease_factor, state.interval_days, state.due_date, state.total_reviews)
    first = apply_review(state, "incorrect", "2026-03-05")
    second = apply_review(state, "incorrect", "2026-03-05")
    assert first == second
    assert (state.ease_factor, state.interval_days, state.due_date, state.total_reviews) == snapshot
    assert isinstance(first, ScheduleState)
    assert first.card_id == 3


def test_invalid_inputs_raise_clear_errors():
    state = initial_state(1, "2026-01-01")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        initial_state(1, "2026/01/01")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        apply_review(state, "correct", "not-a-date")
    with pytest.raises(ValueError, match="未知结果"):
        apply_review(state, "maybe", "2026-01-01")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        is_due(state, "2026-13-40")


def test_sequence_helper_uses_due_dates():
    states = _run_sequence(["correct", "correct", "correct"])
    assert [s.interval_days for s in states] == [0, 1, 3, 8]
    assert states[-1].due_date == "2026-01-13"
