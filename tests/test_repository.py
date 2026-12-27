"""数据层测试：标签树、班级学生、错题卡片、校对队列。"""

from __future__ import annotations

import uuid

import pytest

from wengu.cards import repository as repo
from wengu.cards import tags
from wengu.cards.service import (
    confirm_draft,
    next_pending_draft,
    reject_draft,
    undo_confirm_draft,
    undo_last_confirm,
)
from wengu.models import DraftStatus
from wengu.scheduler.service import grade_batch


def _insert_draft(conn, class_id: int, *, text: str = "1. 计算：1 + 1 = ______。", region_index: int = 0):
    sha = uuid.uuid4().hex
    with conn:
        batch = conn.execute(
            """
            INSERT INTO ocr_batches(class_id, source_image, sha256, engine, segment_count, skew_angle, created_at)
            VALUES(?, 'scan.png', ?, 'sidecar', 1, 0.0, '2026-12-20T00:00:00+00:00')
            """,
            (class_id, sha),
        )
        batch_id = int(batch.lastrowid)
        draft = conn.execute(
            """
            INSERT INTO ocr_drafts(batch_id, region_index, source_image, crop_path, bbox, ocr_text, ocr_confidence,
                                   engine, status, created_at)
            VALUES(?, ?, 'scan.png', 'crops/x.png', '[0,0,10,10]', ?, NULL, 'sidecar', 'pending',
                   '2026-12-20T00:00:00+00:00')
            """,
            (batch_id, region_index, text),
        )
        return batch_id, int(draft.lastrowid)


# ---------------------------------------------------------------------------
# 标签树
# ---------------------------------------------------------------------------
def test_import_label_pack_is_idempotent_and_hierarchical(conn):
    first_again = tags.import_label_pack(conn)
    assert first_again == 0  # 夹具已导入一次
    points = tags.list_knowledge_points(conn)
    by_path = {p.path: p for p in points}
    leaf = by_path["数学/数与代数/一元一次方程"]
    assert leaf.name == "一元一次方程" and leaf.depth == 2
    parent = by_path["数学/数与代数"]
    assert leaf.parent_id == parent.id
    assert by_path["数学"].parent_id is None
    assert by_path["英语/语法/一般现在时"].depth == 2

    with conn:
        new_id = tags.ensure_point(conn, "物理/力学/牛顿第一定律")
        assert tags.ensure_point(conn, "物理/力学/牛顿第一定律") == new_id
    new_points = {p.path: p for p in tags.list_knowledge_points(conn)}
    assert new_points["物理"].parent_id is None
    assert new_points["物理/力学"].parent_id == new_points["物理"].id
    assert new_points["物理/力学/牛顿第一定律"].id == new_id
    with pytest.raises(ValueError, match="不能为空"):
        tags.ensure_point(conn, " / ")


def test_resolve_point_by_id_path_and_unique_name(conn):
    points = {p.path: p for p in tags.list_knowledge_points(conn)}
    target = points["数学/数与代数/有理数运算"]
    assert tags.resolve_point(conn, target.id).id == target.id
    assert tags.resolve_point(conn, str(target.id)).id == target.id
    assert tags.resolve_point(conn, "数学/数与代数/有理数运算").id == target.id
    assert tags.resolve_point(conn, "有理数运算").id == target.id
    assert tags.resolve_point(conn, "数学／数与代数／有理数运算").id == target.id

    with pytest.raises(ValueError, match="找不到知识点"):
        tags.resolve_point(conn, "不存在的知识点")
    with pytest.raises(ValueError, match="知识点不存在"):
        tags.resolve_point(conn, 99999)

    # 同名知识点必须用完整路径区分
    with conn:
        tags.ensure_point(conn, "数学/专项/计算")
        tags.ensure_point(conn, "物理/专项/计算")
    with pytest.raises(ValueError, match="不唯一"):
        tags.resolve_point(conn, "计算")
    points = {p.path: p for p in tags.list_knowledge_points(conn)}
    assert tags.resolve_point(conn, "数学/专项/计算").id == points["数学/专项/计算"].id


# ---------------------------------------------------------------------------
# 班级与学生
# ---------------------------------------------------------------------------
def test_class_and_student_management(conn):
    with conn:
        class_id = repo.create_class(conn, "  八年级(1)班  ", "八年级")
    classroom = repo.get_class(conn, class_id)
    assert classroom.name == "八年级(1)班" and classroom.grade == "八年级"
    assert repo.list_classes(conn)[-1].id == class_id
    with pytest.raises(ValueError, match="班级名称不能为空"):
        with conn:
            repo.create_class(conn, "   ")
    with pytest.raises(ValueError, match="班级不存在"):
        repo.get_class(conn, 99999)

    with conn:
        stu1 = repo.create_student(conn, class_id, "张三")
        stu2 = repo.create_student(conn, class_id, "李四")
    assert repo.get_student(conn, stu1).student_no == "01"
    assert repo.get_student(conn, stu2).student_no == "02"
    assert [s.name for s in repo.list_students(conn, class_id)] == ["张三", "李四"]
    with pytest.raises(ValueError, match="已存在"):
        with conn:
            repo.create_student(conn, class_id, "王五", "01")
    with pytest.raises(ValueError, match="姓名不能为空"):
        with conn:
            repo.create_student(conn, class_id, "  ")


# ---------------------------------------------------------------------------
# 错题卡片
# ---------------------------------------------------------------------------
def test_create_card_initializes_schedule_and_primary_point(conn, classroom):
    class_id = classroom["class_id"]
    math_ids = [classroom["points"]["数学/数与代数/一元一次方程"], classroom["points"]["数学/数与代数/整式的加减"]]
    with conn:
        card_id = repo.create_card(
            conn,
            class_id=class_id,
            stem="  解方程：2x = 4。  ",
            answer=" x = 2 ",
            analysis="两边同除以 2。",
            cause="knowledge_gap",
            knowledge_point_ids=math_ids + [math_ids[0]],  # 重复 id 应自动去重
            difficulty=4,
            created_on="2026-12-18",
        )
    card = repo.get_card(conn, card_id)
    assert card.stem == "解方程：2x = 4。" and card.answer == "x = 2"
    assert card.student_id is None and card.scope == "common"
    assert card.cause.value == "knowledge_gap" and card.cause.label == "知识没掌握"
    assert card.difficulty == 4 and card.status == "active" and card.mastery == 0
    assert card.created_at.startswith("2026-12-18")
    assert [kp.point_id for kp in card.knowledge_points] == math_ids
    assert card.primary_point.point_id == math_ids[0]

    schedule = conn.execute("SELECT * FROM schedules WHERE card_id = ?", (card_id,)).fetchone()
    assert schedule["ease_factor"] == 2.5
    assert schedule["interval_days"] == 0 and schedule["total_reviews"] == 0
    assert schedule["due_date"] == "2026-12-18"
    assert schedule["mastered"] == 0


def test_create_card_validates_inputs(conn, classroom):
    class_id = classroom["class_id"]
    point_id = classroom["points"]["数学/数与代数/有理数运算"]
    base = dict(class_id=class_id, stem="题干", answer="答案", cause="calculation", knowledge_point_ids=[point_id])
    with pytest.raises(ValueError, match="题干不能为空"):
        with conn:
            repo.create_card(conn, **{**base, "stem": "   "})
    with pytest.raises(ValueError, match="未知错因"):
        with conn:
            repo.create_card(conn, **{**base, "cause": "lazy"})
    with pytest.raises(ValueError, match="难度"):
        with conn:
            repo.create_card(conn, **{**base, "difficulty": 6})
    with pytest.raises(ValueError, match="知识点不存在"):
        with conn:
            repo.create_card(conn, **{**base, "knowledge_point_ids": [98765]})
    with pytest.raises(ValueError, match="不属于该班级"):
        with conn:
            other_class = repo.create_class(conn, "别的班")
            other_student = repo.create_student(conn, other_class, "外班学生")
            repo.create_card(conn, **base, student_id=other_student)
    assert repo.list_cards(conn, class_id=class_id) == []


def test_cards_can_omit_knowledge_points_and_filter_by_scope(conn, classroom):
    class_id = classroom["class_id"]
    stu_a = classroom["student_ids"][0]
    point_id = classroom["points"]["数学/数与代数/有理数运算"]
    with conn:
        common_id = repo.create_card(
            conn, class_id=class_id, stem="共性题", answer="A", cause="misread",
            knowledge_point_ids=[], created_on="2026-12-01",
        )
        personal_id = repo.create_card(
            conn, class_id=class_id, stem="甲的个人题", answer="B", cause="expression",
            knowledge_point_ids=[point_id], student_id=stu_a, created_on="2026-12-02",
        )
    common = repo.get_card(conn, common_id)
    assert common.knowledge_points == () and common.primary_point is None
    assert common.scope == "common"
    assert repo.get_card(conn, personal_id).scope == "personal"

    assert [c.id for c in repo.list_cards(conn, class_id=class_id, scope="common")] == [common_id]
    assert [c.id for c in repo.list_cards(conn, class_id=class_id, scope="personal")] == [personal_id]
    assert [c.id for c in repo.list_cards(conn, class_id=class_id, student_id=stu_a)] == [personal_id]
    assert {c.id for c in repo.list_cards(conn, class_id=class_id)} == {common_id, personal_id}
    with pytest.raises(ValueError, match="scope"):
        repo.list_cards(conn, class_id=class_id, scope="invalid")


def test_list_cards_date_filter_bulk_loading_and_get_cards_by_ids(conn, classroom):
    class_id = classroom["class_id"]
    p1 = classroom["points"]["数学/数与代数/有理数运算"]
    p2 = classroom["points"]["英语/语法/一般现在时"]
    with conn:
        c1 = repo.create_card(
            conn, class_id=class_id, stem="十二月一日", answer="A", cause="calculation",
            knowledge_point_ids=[p2, p1], created_on="2026-12-01",
        )
        c2 = repo.create_card(
            conn, class_id=class_id, stem="十二月五日", answer="B", cause="calculation",
            created_on="2026-12-05",
        )
        c3 = repo.create_card(
            conn, class_id=class_id, stem="十二月十日", answer="C", cause="misread",
            created_on="2026-12-10",
        )

    # 录入日期过滤下推到 SQL（含边界日）
    assert [c.id for c in repo.list_cards(conn, class_id=class_id, created_on_or_before="2026-12-05")] == [c1, c2]
    assert [c.id for c in repo.list_cards(conn, class_id=class_id, created_on_or_before="2026-12-09")] == [c1, c2]
    assert [c.id for c in repo.list_cards(conn, class_id=class_id, created_on_or_before="2026-12-10")] == [c1, c2, c3]
    assert repo.list_cards(conn, class_id=class_id, created_on_or_before="2026-11-30") == []
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        repo.list_cards(conn, class_id=class_id, created_on_or_before="2026/12/05")

    # 列表批量加载知识点后，主知识点仍排第一
    listed = repo.list_cards(conn, class_id=class_id)
    assert [c.id for c in listed] == [c1, c2, c3]
    assert [kp.point_id for kp in listed[0].knowledge_points] == [p2, p1]
    assert listed[0].primary_point.point_id == p2

    # 批量取卡保持传入顺序、允许重复，缺失卡片明确报错
    assert [c.id for c in repo.get_cards_by_ids(conn, [c3, c1, c3])] == [c3, c1, c3]
    assert repo.get_cards_by_ids(conn, []) == []
    with pytest.raises(ValueError, match=r"id=99999"):
        repo.get_cards_by_ids(conn, [c1, 99999])

    # 卡片 + 调度摘要接口在批量查询下字段完整、过滤生效
    views = repo.list_cards_with_schedule(conn, class_id=class_id, created_on_or_before="2026-12-05")
    assert [v["id"] for v in views] == [c1, c2]
    assert views[0]["primary_point_path"] == "英语/语法/一般现在时"
    assert views[0]["ease_factor"] == 2.5 and views[0]["due_date"] == "2026-12-01"
    assert views[0]["knowledge_points"][0] == {"point_id": p2, "path": "英语/语法/一般现在时", "is_primary": True}


def test_list_cards_with_schedule_query_count_is_bounded(conn, classroom):
    """性能回归：列表接口不得退化为按卡片 N+1 查询。"""
    class_id = classroom["class_id"]
    point_id = classroom["points"]["数学/数与代数/有理数运算"]
    with conn:
        for index in range(8):
            repo.create_card(
                conn, class_id=class_id, stem=f"批量题 {index}", answer="A", cause="calculation",
                knowledge_point_ids=[point_id], created_on="2026-12-01",
            )
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        result = repo.list_cards_with_schedule(conn, class_id=class_id)
    finally:
        conn.set_trace_callback(None)
    assert len(result) == 8
    assert all(item["primary_point_path"] == "数学/数与代数/有理数运算" for item in result)
    assert len(statements) <= 4  # 卡片 1 + 知识点批量 1 + 调度批量 1（留 1 条余量）


def test_update_archive_and_card_schedule_view(conn, classroom):
    class_id = classroom["class_id"]
    point_id = classroom["points"]["数学/数与代数/有理数运算"]
    other_point = classroom["points"]["英语/语法/一般现在时"]
    with conn:
        card_id = repo.create_card(
            conn, class_id=class_id, stem="原题干", answer="原答案", cause="calculation",
            knowledge_point_ids=[point_id], difficulty=2, created_on="2026-12-10",
        )
    with conn:
        repo.update_card(
            conn, card_id, stem="新题干", answer="新答案", analysis="补充解析",
            cause="misread", difficulty=5, knowledge_point_ids=[other_point],
        )
    card = repo.get_card(conn, card_id)
    assert (card.stem, card.answer, card.analysis, card.cause.value, card.difficulty) == (
        "新题干", "新答案", "补充解析", "misread", 5
    )
    assert [kp.point_id for kp in card.knowledge_points] == [other_point]
    with pytest.raises(ValueError, match="难度"):
        with conn:
            repo.update_card(conn, card_id, difficulty=0)
    with pytest.raises(ValueError, match="题干不能为空"):
        with conn:
            repo.update_card(conn, card_id, stem="  ")

    with conn:
        repo.update_card(conn, card_id, knowledge_point_ids=[])
    assert repo.get_card(conn, card_id).primary_point is None

    with conn:
        repo.archive_card(conn, card_id)
    archived = repo.get_card(conn, card_id)
    assert archived.status == "archived"
    assert repo.list_cards(conn, class_id=class_id, status="active") == []
    assert [c.id for c in repo.list_cards(conn, class_id=class_id, status="archived")] == [card_id]

    views = repo.list_cards_with_schedule(conn, class_id=class_id, status="archived")
    assert len(views) == 1
    assert views[0]["due_date"] == "2026-12-10" and views[0]["ease_factor"] == 2.5
    assert views[0]["primary_point_path"] is None


# ---------------------------------------------------------------------------
# 校对队列
# ---------------------------------------------------------------------------
def test_confirm_draft_creates_card_and_is_atomic(conn, classroom):
    class_id = classroom["class_id"]
    stu_a = classroom["student_ids"][0]
    point_id = classroom["points"]["数学/数与代数/一元一次方程"]
    _, draft_id = _insert_draft(conn, class_id, text="1. 解方程：x + 1 = 2。")
    with conn:
        repo.create_class(conn, "其他班")

    draft = repo.get_draft(conn, draft_id)
    assert draft.status is DraftStatus.PENDING and draft.class_id == class_id
    assert draft.ocr_text.startswith("1. 解方程")

    # 非法知识点 → 整笔回滚：草稿仍待校对、不产生卡片
    with pytest.raises(ValueError, match="知识点不存在"):
        confirm_draft(
            conn, draft_id, stem=draft.ocr_text, answer="x = 1", cause="calculation",
            knowledge_point_ids=[88888], student_id=stu_a,
        )
    assert repo.get_draft(conn, draft_id).status is DraftStatus.PENDING
    assert repo.list_cards(conn, class_id=class_id) == []

    card_id = confirm_draft(
        conn, draft_id, stem=draft.ocr_text, answer="x = 1", analysis="移项得 x = 1。",
        cause="calculation", knowledge_point_ids=[point_id], difficulty=2, student_id=stu_a,
        reviewed_on="2026-12-21",
    )
    confirmed = repo.get_draft(conn, draft_id)
    assert confirmed.status is DraftStatus.CONFIRMED
    assert confirmed.confirmed_card_id == card_id
    card = repo.get_card(conn, card_id)
    assert card.student_id == stu_a and card.answer == "x = 1"
    assert card.created_at.startswith("2026-12-21")
    assert conn.execute("SELECT due_date FROM schedules WHERE card_id = ?", (card_id,)).fetchone()[0] == "2026-12-21"
    assert conn.execute("SELECT source_draft_id FROM cards WHERE id = ?", (card_id,)).fetchone()[0] == draft_id

    # 重复校对被拒绝
    with pytest.raises(ValueError, match="不能重复校对"):
        confirm_draft(conn, draft_id, stem="again", answer="x", cause="calculation")
    assert repo.count_drafts(conn) == 0


def test_reject_draft_and_pending_helpers(conn, classroom):
    class_id = classroom["class_id"]
    _, draft1 = _insert_draft(conn, class_id, region_index=0)
    _, draft2 = _insert_draft(conn, class_id, region_index=1)
    assert [d.id for d in repo.list_drafts(conn, status="pending")] == [draft1, draft2]
    assert repo.count_drafts(conn) == 2
    assert next_pending_draft(conn).id == draft1
    assert next_pending_draft(conn, after_id=draft1).id == draft2
    assert next_pending_draft(conn, after_id=draft2).id == draft1  # 回到队首

    reject_draft(conn, draft1)
    assert repo.get_draft(conn, draft1).status is DraftStatus.REJECTED
    assert [d.id for d in repo.list_drafts(conn, status="pending")] == [draft2]
    assert next_pending_draft(conn, after_id=draft1).id == draft2
    with pytest.raises(ValueError, match="不能忽略"):
        reject_draft(conn, draft1)
    with pytest.raises(ValueError, match="草稿不存在"):
        repo.get_draft(conn, 99999)


def test_update_card_can_change_scope_with_validation(conn, classroom):
    class_id = classroom["class_id"]
    stu_a, stu_b = classroom["student_ids"]
    point_id = classroom["points"]["数学/数与代数/有理数运算"]
    with conn:
        other_class = repo.create_class(conn, "其他班")
        other_student = repo.create_student(conn, other_class, "外班学生")
        card_id = repo.create_card(
            conn, class_id=class_id, stem="归属测试", answer="A", cause="calculation",
            knowledge_point_ids=[point_id], created_on="2026-12-10",
        )

    with conn:
        repo.update_card(conn, card_id, student_id=stu_a)
    card = repo.get_card(conn, card_id)
    assert card.student_id == stu_a and card.scope == "personal"
    assert [kp.point_id for kp in card.knowledge_points] == [point_id]  # 其余字段不受影响

    with pytest.raises(ValueError, match="不属于该班级"):
        with conn:
            repo.update_card(conn, card_id, student_id=other_student)
    assert repo.get_card(conn, card_id).student_id == stu_a

    with pytest.raises(ValueError, match="学生不存在"):
        with conn:
            repo.update_card(conn, card_id, student_id=99999)

    with conn:
        repo.update_card(conn, card_id, student_id=None)
    assert repo.get_card(conn, card_id).student_id is None
    assert repo.get_card(conn, card_id).scope == "common"

    # 不传 student_id 时不改变归属
    with conn:
        repo.update_card(conn, card_id, student_id=stu_b)
        repo.update_card(conn, card_id, stem="只改题干")
    card = repo.get_card(conn, card_id)
    assert card.student_id == stu_b and card.stem == "只改题干"


def test_undo_confirm_draft_restores_pending_and_deletes_card(conn, classroom):
    class_id = classroom["class_id"]
    stu_a = classroom["student_ids"][0]
    point_id = classroom["points"]["数学/数与代数/一元一次方程"]
    _, draft_id = _insert_draft(conn, class_id, text="1. 解方程：x + 1 = 2。")
    card_id = confirm_draft(
        conn, draft_id, stem="1. 解方程：x + 1 = 2。", answer="x = 1", cause="calculation",
        knowledge_point_ids=[point_id], student_id=stu_a, reviewed_on="2026-12-21",
    )
    assert repo.get_draft(conn, draft_id).status is DraftStatus.CONFIRMED
    assert repo.count_drafts(conn) == 0
    assert repo.get_last_confirmed_draft(conn).id == draft_id

    undone_card = undo_confirm_draft(conn, draft_id)
    assert undone_card == card_id
    restored = repo.get_draft(conn, draft_id)
    assert restored.status is DraftStatus.PENDING
    assert restored.confirmed_card_id is None
    assert repo.count_drafts(conn) == 1
    assert conn.execute("SELECT COUNT(*) FROM cards WHERE id = ?", (card_id,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM schedules WHERE card_id = ?", (card_id,)).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM card_knowledge_points WHERE card_id = ?", (card_id,)
    ).fetchone()[0] == 0
    assert repo.get_last_confirmed_draft(conn) is None
    assert [item.id for item in repo.list_cards(conn, class_id=class_id)] == []

    # 撤销后可重新校对入库
    new_card_id = confirm_draft(
        conn, draft_id, stem="1. 解方程：x + 1 = 2。", answer="x = 1", cause="calculation",
        knowledge_point_ids=[point_id], reviewed_on="2026-12-22",
    )
    assert new_card_id != card_id
    assert repo.get_draft(conn, draft_id).status is DraftStatus.CONFIRMED
    assert repo.get_card(conn, new_card_id).source_draft_id == draft_id


def test_undo_confirm_guards_and_undo_last(conn, classroom):
    class_id = classroom["class_id"]
    _, draft1 = _insert_draft(conn, class_id, region_index=0)
    _, draft2 = _insert_draft(conn, class_id, region_index=1)
    _, draft3 = _insert_draft(conn, class_id, region_index=2)
    _, draft4 = _insert_draft(conn, class_id, region_index=3)

    with pytest.raises(ValueError, match="没有可撤销"):
        undo_last_confirm(conn)
    with pytest.raises(ValueError, match="不是已确认状态"):
        undo_confirm_draft(conn, draft1)
    with pytest.raises(ValueError, match="草稿不存在"):
        undo_confirm_draft(conn, 99999)

    card1 = confirm_draft(conn, draft1, stem="题一", answer="A", cause="calculation", reviewed_on="2026-12-20")
    card2 = confirm_draft(conn, draft2, stem="题二", answer="B", cause="calculation", reviewed_on="2026-12-21")
    card3 = confirm_draft(conn, draft3, stem="题三", answer="C", cause="calculation", reviewed_on="2026-12-21")
    card4 = confirm_draft(conn, draft4, stem="题四", answer="D", cause="calculation", reviewed_on="2026-12-22")

    # 最近一次确认：按 reviewed_at、id 倒序 → draft4
    assert repo.get_last_confirmed_draft(conn).id == draft4
    undone_draft, undone_card = undo_last_confirm(conn)
    assert (undone_draft, undone_card) == (draft4, card4)
    assert repo.get_draft(conn, draft4).status is DraftStatus.PENDING

    # 有复习记录的卡片不可撤销，且失败不改变任何状态
    grade_batch(conn, [(card2, "correct")], "2026-12-25")
    with pytest.raises(ValueError, match="已有复习记录"):
        undo_confirm_draft(conn, draft2)
    assert repo.get_draft(conn, draft2).status is DraftStatus.CONFIRMED
    assert repo.get_card(conn, card2).status == "active"

    # 已用于组卷的卡片不可撤销
    with conn:
        repo.save_paper(
            conn, class_id=class_id, kind="common", student_id=None, title="共性卷",
            paper_date="2026-12-25", card_ids=[card3], pdf_path="paper.pdf",
        )
    with pytest.raises(ValueError, match="已用于组卷"):
        undo_confirm_draft(conn, draft3)
    assert repo.get_draft(conn, draft3).status is DraftStatus.CONFIRMED
    assert repo.get_card(conn, card3).id == card3

    # 已归档卡片不可撤销
    with conn:
        repo.archive_card(conn, card1)
    with pytest.raises(ValueError, match="已归档"):
        undo_confirm_draft(conn, draft1)
    assert repo.get_card(conn, card1).status == "archived"

    # 班级过滤：其他班级没有可撤销记录
    other_class = None
    with conn:
        other_class = repo.create_class(conn, "另一个班")
    with pytest.raises(ValueError, match="没有可撤销"):
        undo_last_confirm(conn, class_id=other_class)
    assert repo.get_draft(conn, draft2).status is DraftStatus.CONFIRMED
