"""学期调度仿真测试：验证“难题高频复现、已掌握不过度安排、结果可复现”。"""

from __future__ import annotations

from wengu.models import Grade
from wengu.scheduler.simulation import PATTERNS, run_semester_simulation


def test_semester_simulation_passes_all_invariants():
    result = run_semester_simulation()
    assert result.weeks == 16
    assert result.summary["cards_per_pattern"] == 8
    assert len(result.events) > 300

    checks = result.summary["checks"]
    assert checks["interval_bounds_ok"] is True
    assert checks["interval_bound_violations"] == 0
    assert checks["tightening_ok"] is True
    assert checks["tightening_checks"] > 100
    assert checks["tightening_violations"] == 0
    assert checks["mastered_interval_floor_ok"] is True
    assert checks["mastered_under_scheduled"] is True
    assert checks["mastered_floor_violations"] == 0

    patterns = result.summary["patterns"]
    assert set(patterns) == set(PATTERNS)
    # 连续答错：始终 1 天复现、从不判定掌握、EF 触底 1.3
    assert patterns["always_wrong"]["avg_final_interval_days"] == 1.0
    assert patterns["always_wrong"]["mastered_cards"] == 0
    assert patterns["always_wrong"]["min_final_ef"] <= 1.3 + 1e-9
    # 始终答对：全部掌握，间隔停在 42 天上限，复习次数显著少于困难题
    assert patterns["always_right"]["mastered_cards"] == 8
    assert patterns["always_right"]["avg_final_interval_days"] == 42.0
    assert patterns["always_right"]["avg_reviews_per_card"] < patterns["always_wrong"]["avg_reviews_per_card"]
    assert patterns["always_right"]["avg_reviews_per_card"] <= 8.0
    # 后进生：前三次答错后开始答对，间隔被逐步拉长并最终掌握
    assert patterns["late_learner"]["mastered_cards"] >= 1
    assert patterns["late_learner"]["avg_final_interval_days"] > 1.0
    # 反复遗忘型：始终在短间隔与波动中，掌握数明显少于始终答对型
    assert patterns["forgetful"]["mastered_cards"] < patterns["always_right"]["mastered_cards"]


def test_consecutive_incorrect_events_never_widen_interval_or_ef():
    result = run_semester_simulation()
    previous = {}
    checked = 0
    for event in result.events:
        assert 1 <= event.interval_after <= 42
        if event.grade is Grade.INCORRECT:
            assert event.ef_after <= event.ef_before + 1e-9
            assert event.interval_after == 1
            if event.card_id in previous:
                prior = previous[event.card_id]
                assert event.interval_after <= prior.interval_after
                assert event.ef_after <= prior.ef_after + 1e-9
                checked += 1
        if event.mastered_after:
            assert event.interval_after >= 28
        previous[event.card_id] = event
    assert checked == result.summary["checks"]["tightening_checks"] > 100


def test_mastered_cards_are_not_over_scheduled():
    result = run_semester_simulation()
    mastered_events = [e for e in result.events if e.mastered_after]
    assert mastered_events
    assert all(e.interval_after >= 28 for e in mastered_events)
    # 已掌握的卡：本次复习后至少 28 天才再次到期（仿真按周检查 → 至少间隔 4 周）。
    # 若之后答错，掌握状态失效，允许回到短间隔（难题高频复现）。
    by_card = {}
    for event in result.events:
        by_card.setdefault(event.card_id, []).append(event)
    mastered_followups = 0
    for events in by_card.values():
        for current, following in zip(events, events[1:]):
            if current.mastered_after:
                assert following.week - current.week >= 4
                mastered_followups += 1
    assert mastered_followups > 0


def test_simulation_is_fully_reproducible():
    first = run_semester_simulation()
    second = run_semester_simulation()
    assert first.digest() == second.digest()
    assert first.summary == second.summary
    third = run_semester_simulation(seed=7)
    # 只有含随机性的 steady 模式受影响；确定性摘要应发生变化
    assert third.digest() != first.digest()
    assert third.summary["checks"]["tightening_ok"] is True


def test_simulation_respects_custom_config():
    from wengu.config import SchedulerConfig

    cfg = SchedulerConfig(max_interval=21, mastered_streak=3, mastered_interval=14)
    result = run_semester_simulation(weeks=12, cards_per_pattern=4, cfg=cfg)
    assert max(event.interval_after for event in result.events) <= 21
    assert result.summary["checks"]["interval_bounds_ok"] is True
    assert result.summary["checks"]["tightening_ok"] is True
    assert result.summary["checks"]["mastered_interval_floor_ok"] is True
    assert result.summary["config"]["max_interval"] == 21
