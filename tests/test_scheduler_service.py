"""调度服务测试：批量录入原子性、到期队列、优先级与过滤。"""

from __future__ import annotations

import pytest

from wengu.cards import repository as repo
from wengu.scheduler.service import (
    compute_priority,
    due_queue,
    get_last_review_batch,
    get_schedule,
    grade_batch,
    record_review,
    undo_last_grade_batch,
)


def _card(conn, classroom, **kwargs):
    defaults = dict(
        class_id=classroom["class_id"],
        stem="计算：1 + 1 = ______。",
        answer="2",
        cause="calculation",
        knowledge_point_ids=[classroom["points"]["数学/数与代数/有理数运算"]],
        difficulty=3,
        created_on="2026-12-01",
    )
    defaults.update(kwargs)
    with conn:
        return repo.create_card(conn, **defaults)


def test_grade_batch_updates_schedule_and_records_reviews(conn, classroom):
    class_id = classroom["class_id"]
    c1 = _card(conn, classroom, stem="第一次答对")
    c2 = _card(conn, classroom, stem="第一次答错", difficulty=5, cause="knowledge_gap")
    with conn:
        paper_id = repo.save_paper(
            conn, class_id=class_id, kind="common", student_id=None, title="测试卷",
            paper_date="2026-12-05", card_ids=[c1, c2], pdf_path="x.pdf",
        )

    outcomes = grade_batch(conn, [(c1, "correct"), (c2, "错")], "2026-12-05", paper_id=paper_id)
    assert [o.card_id for o in outcomes] == [c1, c2]
    assert outcomes[0].grade.value == "correct" and outcomes[0].interval_after == 1
    assert outcomes[0].due_after == "2026-12-06" and outcomes[0].mastery_after == 47
    assert outcomes[1].grade.value == "incorrect" and outcomes[1].interval_after == 1
    assert outcomes[1].due_after == "2026-12-06" and outcomes[1].ef_after == pytest.approx(2.18)
    assert outcomes[1].mastery_after == 15  # 0.4×EF 归一化(0.587) − 0.08×1 次遗忘 = 15 分

    s1 = get_schedule(conn, c1)
    assert (s1.repetitions, s1.streak, s1.lapses, s1.total_reviews, s1.due_date) == (1, 1, 0, 1, "2026-12-06")
    s2 = get_schedule(conn, c2)
    assert (s2.repetitions, s2.streak, s2.lapses, s2.total_reviews) == (0, 0, 1, 1)
    assert repo.get_card(conn, c1).mastery == 47
    assert repo.get_card(conn, c2).mastery == 15

    reviews = repo.list_reviews(conn)
    assert len(reviews) == 2
    assert reviews[0]["paper_id"] == paper_id and reviews[0]["reviewed_on"] == "2026-12-05"
    assert reviews[0]["grade"] == "correct" and reviews[0]["quality"] == 4
    assert reviews[1]["quality"] == 2 and reviews[1]["interval_after"] == 1


def test_grade_batch_is_atomic_on_any_invalid_entry(conn, classroom):
    c1 = _card(conn, classroom, stem="合法卡片")
    c2 = _card(conn, classroom, stem="合法卡片二")
    archived_id = _card(conn, classroom, stem="已归档卡片")
    with conn:
        repo.archive_card(conn, archived_id)

    with pytest.raises(ValueError, match="不存在"):
        grade_batch(conn, [(c1, "correct"), (99999, "correct")], "2026-12-05")
    with pytest.raises(ValueError, match="已归档"):
        grade_batch(conn, [(c1, "correct"), (archived_id, "correct")], "2026-12-05")
    with pytest.raises(ValueError, match="重复"):
        grade_batch(conn, [(c1, "correct"), (c1, "incorrect")], "2026-12-05")
    with pytest.raises(ValueError, match="未知结果"):
        grade_batch(conn, [(c1, "correct"), (c2, "unsure")], "2026-12-05")
    with pytest.raises(ValueError, match="为空"):
        grade_batch(conn, [], "2026-12-05")
    # 失败的批次不产生复习记录，也不留下可撤销批次
    assert repo.list_reviews(conn) == []
    assert get_last_review_batch(conn) is None
    with pytest.raises(ValueError, match="没有可撤销"):
        undo_last_grade_batch(conn)

    # 以上失败均不得留下任何副作用
    state = get_schedule(conn, c1)
    assert state.total_reviews == 0 and state.due_date == "2026-12-01" and state.interval_days == 0
    assert repo.get_card(conn, c1).mastery == 0
    assert repo.list_reviews(conn) == []


def test_undo_last_grade_batch_restores_previous_state(conn, classroom):
    c1 = _card(conn, classroom, stem="撤销用题一")
    c2 = _card(conn, classroom, stem="撤销用题二", difficulty=5, cause="knowledge_gap")
    before1, before2 = get_schedule(conn, c1), get_schedule(conn, c2)
    assert repo.get_card(conn, c1).mastery == 0 and repo.get_card(conn, c2).mastery == 0

    grade_batch(conn, [(c1, "correct"), (c2, "incorrect")], "2026-12-05")
    batch = get_last_review_batch(conn)
    assert batch is not None
    assert (batch["reviewed_on"], batch["entry_count"], batch["paper_id"]) == ("2026-12-05", 2, None)
    assert len(repo.list_reviews(conn)) == 2
    assert get_schedule(conn, c1) != before1 and repo.get_card(conn, c1).mastery != 0

    result = undo_last_grade_batch(conn)
    assert (result.batch_id, result.reviewed_on, result.card_ids, result.restored_count) == (
        batch["id"], "2026-12-05", (c1, c2), 2
    )
    assert result.to_dict() == {
        "batch_id": batch["id"],
        "reviewed_on": "2026-12-05",
        "card_ids": [c1, c2],
        "restored_count": 2,
    }
    assert get_schedule(conn, c1) == before1 and get_schedule(conn, c2) == before2
    assert repo.get_card(conn, c1).mastery == 0 and repo.get_card(conn, c2).mastery == 0
    assert repo.list_reviews(conn) == []
    assert get_last_review_batch(conn) is None

    # 已撤销的最近一批不能重复撤销
    with pytest.raises(ValueError, match="已经撤销"):
        undo_last_grade_batch(conn)

    # 撤销后可重新提交并再次撤销（不连锁回退更早的提交）
    grade_batch(conn, [(c1, "correct")], "2026-12-06")
    assert get_last_review_batch(conn)["entry_count"] == 1
    undo_last_grade_batch(conn)
    assert repo.list_reviews(conn) == []

    # 单条录入 record_review 不属于批量提交，不产生新的可撤销批次
    record_review(conn, c1, "correct", "2026-12-07")
    assert get_last_review_batch(conn) is None
    with pytest.raises(ValueError, match="已经撤销"):
        undo_last_grade_batch(conn)


def test_undo_last_grade_batch_guards_newer_reviews_and_manual_changes(conn, classroom):
    c1 = _card(conn, classroom, stem="守卫题一")
    c2 = _card(conn, classroom, stem="守卫题二")
    grade_batch(conn, [(c1, "correct"), (c2, "correct")], "2026-12-05")

    # c1 后续又单条复习了一次（不产生新批次），该批不能被撤销
    record_review(conn, c1, "incorrect", "2026-12-06")
    assert len(repo.list_reviews(conn)) == 3
    with pytest.raises(ValueError, match="更新的复习记录"):
        undo_last_grade_batch(conn)
    assert len(repo.list_reviews(conn)) == 3
    assert get_last_review_batch(conn) is not None

    # 新卡片的批次：手工改动调度状态后拒绝撤销，且不产生半成品
    c3 = _card(conn, classroom, stem="守卫题三")
    grade_batch(conn, [(c3, "correct")], "2026-12-07")
    assert get_last_review_batch(conn)["entry_count"] == 1
    with conn:
        conn.execute("UPDATE schedules SET interval_days = interval_days + 1 WHERE card_id = ?", (c3,))
    reviews_before = len(repo.list_reviews(conn))
    with pytest.raises(ValueError, match="调度状态与提交时不一致"):
        undo_last_grade_batch(conn)
    assert len(repo.list_reviews(conn)) == reviews_before
    assert get_last_review_batch(conn) is not None


def test_undo_last_grade_batch_guards_archived_and_missing_records(conn, classroom):
    c1 = _card(conn, classroom, stem="归档守卫题")
    grade_batch(conn, [(c1, "correct")], "2026-12-05")
    with conn:
        repo.archive_card(conn, c1)
    with pytest.raises(ValueError, match="已归档"):
        undo_last_grade_batch(conn)
    assert len(repo.list_reviews(conn)) == 1

    c2 = _card(conn, classroom, stem="记录被改动题")
    grade_batch(conn, [(c2, "correct")], "2026-12-06")
    with conn:
        conn.execute("DELETE FROM reviews WHERE card_id = ?", (c2,))
    with pytest.raises(ValueError, match="复习记录已变化"):
        undo_last_grade_batch(conn)
    assert get_last_review_batch(conn) is not None


def test_record_review_single_and_archived_rejected(conn, classroom):
    c1 = _card(conn, classroom)
    outcome = record_review(conn, c1, "correct", "2026-12-02")
    assert outcome.interval_after == 1 and outcome.due_after == "2026-12-03"
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        record_review(conn, c1, "correct", "2026/12/02")
    with conn:
        repo.archive_card(conn, c1)
    with pytest.raises(ValueError, match="已归档"):
        record_review(conn, c1, "correct", "2026-12-03")
    assert len(repo.list_reviews(conn, c1)) == 1


def test_due_queue_priority_sorting_and_filters(conn, classroom):
    class_id = classroom["class_id"]
    stu_a, stu_b = classroom["student_ids"]

    # A：普通新卡（12-01 到期）
    card_a = _card(conn, classroom, stem="普通新卡", difficulty=2, cause="calculation")
    # B：反复答错的高优先级难题（12-01、12-02 两次答错 → 12-03 到期、逾期更久）
    card_b = _card(conn, classroom, stem="反复错难题", difficulty=5, cause="knowledge_gap")
    grade_batch(conn, [(card_b, "incorrect")], "2026-12-01")
    grade_batch(conn, [(card_b, "incorrect")], "2026-12-02")
    # C：已掌握且到期（11-01 录入，4 次答对后 11-13+28=12-11 到期）
    card_c = _card(conn, classroom, stem="已掌握卡", difficulty=3, created_on="2026-11-01")
    for date in ("2026-11-01", "2026-11-02", "2026-11-05", "2026-11-13"):
        grade_batch(conn, [(card_c, "correct")], date)
    # D：今日刚答对 → 明天才到期（12-15 不在队列）
    card_d = _card(conn, classroom, stem="未到期卡", created_on="2026-12-14")
    grade_batch(conn, [(card_d, "correct")], "2026-12-15")
    # E：另一位学生的个人卡
    card_e = _card(conn, classroom, stem="学生乙的个人卡", student_id=stu_b)
    # F：与 A 完全同优先级的并列卡（用更大 id 打破平局）
    card_f = _card(conn, classroom, stem="并列普卡", difficulty=2, cause="calculation")

    items = due_queue(conn, class_id=class_id, as_of="2026-12-15")
    ids = [item.card.id for item in items]
    assert ids[0] == card_b  # 高优先级（逾期久、lapses 多、难度高、知识没掌握）
    assert card_d not in ids  # 未到期
    assert card_c in ids and items[-1].card.id == card_c  # 已掌握排最后
    assert ids.index(card_a) < ids.index(card_c) and ids.index(card_f) < ids.index(card_c)
    assert ids.index(card_a) < ids.index(card_f)  # 同优先级按 card_id 升序
    assert set(ids) == {card_a, card_b, card_c, card_e, card_f}

    b_item = items[0]
    assert b_item.overdue_days == 12  # 12-03 到期，12-15 查看
    assert b_item.state.lapses == 2 and b_item.state.mastered is False

    c_item = next(item for item in items if item.card.id == card_c)
    assert c_item.state.mastered is True and c_item.overdue_days == 4

    # 确定性：同样输入重复调用，顺序一致
    assert [item.card.id for item in due_queue(conn, class_id=class_id, as_of="2026-12-15")] == ids

    # 过滤：只看共性 / 只看个人 / 指定学生
    common_ids = [item.card.id for item in due_queue(conn, class_id=class_id, as_of="2026-12-15", scope="common")]
    assert card_e not in common_ids and card_a in common_ids
    personal_ids = [
        item.card.id for item in due_queue(conn, class_id=class_id, as_of="2026-12-15", scope="personal")
    ]
    assert personal_ids == [card_e]
    stu_b_ids = [
        item.card.id for item in due_queue(conn, class_id=class_id, as_of="2026-12-15", student_id=stu_b)
    ]
    assert stu_b_ids == [card_e]
    with pytest.raises(ValueError, match="不能同时指定"):
        due_queue(conn, class_id=class_id, as_of="2026-12-15", scope="common", student_id=stu_a)
    with pytest.raises(ValueError, match="scope"):
        due_queue(conn, class_id=class_id, as_of="2026-12-15", scope="unknown")
    with pytest.raises(ValueError, match="班级不存在"):
        due_queue(conn, class_id=99999, as_of="2026-12-15")
    assert due_queue(conn, class_id=class_id, as_of="2026-11-30") == []  # 所有卡尚未到期

    # 已归档卡片不进入队列
    with conn:
        repo.archive_card(conn, card_a)
    assert card_a not in [item.card.id for item in due_queue(conn, class_id=class_id, as_of="2026-12-15")]


def test_priority_is_pure_and_mastered_gets_penalty(conn, classroom):
    card = repo.get_card(conn, _card(conn, classroom, difficulty=5, cause="knowledge_gap"))
    state = get_schedule(conn, card.id)
    base = compute_priority(card, state, overdue=0)
    assert compute_priority(card, state, overdue=0) == base
    assert compute_priority(card, state, overdue=5) > base
    from dataclasses import replace

    mastered = replace(state, mastered=True)
    assert compute_priority(card, mastered, overdue=0) == pytest.approx(base - 2.0)


def test_due_queue_query_count_is_bounded_and_get_schedules_bulk(conn, classroom):
    """性能回归：到期队列的筛选下推到 SQL，批量取卡/调度状态，查询次数不随卡片数增长。"""
    class_id = classroom["class_id"]
    point_id = classroom["points"]["数学/数与代数/有理数运算"]
    with conn:
        for index in range(10):
            repo.create_card(
                conn, class_id=class_id, stem=f"到期题 {index}", answer="A", cause="calculation",
                knowledge_point_ids=[point_id], created_on="2026-12-01",
            )
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        items = due_queue(conn, class_id=class_id, as_of="2026-12-15")
    finally:
        conn.set_trace_callback(None)
    assert len(items) == 10
    assert len(statements) <= 5  # 班级校验 1 + 到期调度 JOIN 1 + 批量卡片 1 + 批量知识点 1（留 1 条余量）

    from wengu.scheduler.service import get_schedules

    states = get_schedules(conn, [item.card.id for item in items])
    assert len(states) == 10 and all(state.total_reviews == 0 for state in states.values())
    assert get_schedules(conn, []) == {}
