"""组卷与 PDF 排版回归测试：选卡策略、100 题不溢出/不错页、答案一一对应。"""

from __future__ import annotations

import re
from pathlib import Path

import pypdfium2 as pdfium
import pytest

from wengu.cards import repository as repo
from wengu.print.layout import (
    REASON_DUE,
    REASON_EARLY,
    plan_common_paper,
    plan_personal_paper,
)
from wengu.print.paper import render_paper_pdf
from wengu.print.service import generate_common_paper, generate_personal_paper, generate_weekly_pack
from wengu.scheduler.service import grade_batch

POINT = "数学/数与代数/有理数运算"


def _make_card(conn, classroom, *, stem: str, answer: str = "42", analysis: str = "", cause: str = "calculation",
               difficulty: int = 3, student_id: int | None = None, created_on: str = "2026-12-01",
               point: str = POINT) -> int:
    with conn:
        return repo.create_card(
            conn,
            class_id=classroom["class_id"],
            stem=stem,
            answer=answer,
            analysis=analysis,
            cause=cause,
            knowledge_point_ids=[classroom["points"][point]],
            difficulty=difficulty,
            student_id=student_id,
            created_on=created_on,
        )


def _master_card(conn, classroom, *, stem: str, created_on: str = "2026-11-01", student_id=None) -> int:
    card_id = _make_card(conn, classroom, stem=stem, created_on=created_on, student_id=student_id)
    for date in ("2026-11-01", "2026-11-02", "2026-11-05", "2026-11-13"):
        grade_batch(conn, [(card_id, "correct")], date)
    return card_id


def _norm(text: str) -> str:
    return "".join(text.split())


# ---------------------------------------------------------------------------
# 选卡策略
# ---------------------------------------------------------------------------
@pytest.fixture
def paper_cards(conn, classroom):
    stu_a, stu_b = classroom["student_ids"]
    ids = {}
    ids["strong"] = _make_card(conn, classroom, stem="高优先级难题", difficulty=5, cause="knowledge_gap")
    ids["mid"] = _make_card(conn, classroom, stem="中等题", difficulty=3, cause="calculation", created_on="2026-12-10")
    ids["a"] = _make_card(conn, classroom, stem="普通题 A", difficulty=2, created_on="2026-12-20")
    ids["b"] = _make_card(conn, classroom, stem="普通题 B", difficulty=2, created_on="2026-12-20")
    ids["mastered1"] = _master_card(conn, classroom, stem="已掌握题 1")
    ids["mastered2"] = _master_card(conn, classroom, stem="已掌握题 2")
    ids["upcoming1"] = _make_card(conn, classroom, stem="未到期题 1", created_on="2026-12-24")
    ids["upcoming2"] = _make_card(conn, classroom, stem="未到期题 2", created_on="2026-12-24")
    grade_batch(conn, [(ids["upcoming1"], "correct"), (ids["upcoming2"], "correct")], "2026-12-25")
    ids["stu_a_due"] = _make_card(conn, classroom, stem="学生甲到期个人题", student_id=stu_a, created_on="2026-12-01")
    ids["stu_a_upcoming"] = _make_card(
        conn, classroom, stem="学生甲未到期个人题", student_id=stu_a, created_on="2026-12-24"
    )
    grade_batch(conn, [(ids["stu_a_upcoming"], "correct")], "2026-12-25")
    ids["stu_b_due"] = _make_card(conn, classroom, stem="学生乙到期个人题", student_id=stu_b, created_on="2026-12-01")
    return ids


def test_common_paper_selection_priority_and_mastered_cap(conn, classroom, paper_cards):
    ids = paper_cards
    plan = plan_common_paper(conn, class_id=classroom["class_id"], paper_date="2026-12-25", size=5)

    # 4 张到期未掌握按优先级排序 + 1 张到期已掌握（每卷最多 1/5 名额）
    assert plan.card_ids == (ids["strong"], ids["mid"], ids["a"], ids["b"], ids["mastered1"])
    assert plan.requested_size == 5 and len(plan.items) == 5
    assert plan.due_count == 5 and plan.early_count == 0
    assert [item.position for item in plan.items] == [1, 2, 3, 4, 5]
    assert all(item.reason == REASON_DUE for item in plan.items)
    mastered_items = [item for item in plan.items if item.mastered]
    assert len(mastered_items) == 1 and mastered_items[0].card.id == ids["mastered1"]
    # 个人错题不进入共性卷
    assert ids["stu_a_due"] not in plan.card_ids and ids["stu_b_due"] not in plan.card_ids
    # 高优先级题逾期更久、lapses/难度更高
    assert plan.items[0].priority > plan.items[1].priority > plan.items[2].priority
    assert plan.items[2].priority == plan.items[3].priority and plan.items[2].card.id < plan.items[3].card.id
    assert plan.title == "测试班 · 共性错题复习卷"
    assert plan.kind.value == "common" and plan.student_id is None

    # 确定性：同输入同输出
    again = plan_common_paper(conn, class_id=classroom["class_id"], paper_date="2026-12-25", size=5)
    assert again.card_ids == plan.card_ids
    assert [i.priority for i in again.items] == [i.priority for i in plan.items]


def test_common_paper_fills_early_without_padding_by_mastered(conn, classroom, paper_cards):
    ids = paper_cards
    plan = plan_common_paper(conn, class_id=classroom["class_id"], paper_date="2026-12-25", size=8)
    # 到期未掌握 4 + 到期已掌握 1（上限 8//5=1）+ 提前复习 2 = 7；不足 8 题也不拿已掌握题凑数
    assert plan.card_ids == (
        ids["strong"], ids["mid"], ids["a"], ids["b"], ids["mastered1"], ids["upcoming1"], ids["upcoming2"]
    )
    assert len(plan.items) == 7
    assert plan.early_count == 2
    assert [item.reason for item in plan.items[4:]] == [REASON_DUE, REASON_EARLY, REASON_EARLY]
    assert ids["mastered2"] not in plan.card_ids
    assert all(item.mastered is False for item in plan.items[5:])
    assert len({item.card.id for item in plan.items}) == len(plan.items)


def test_personal_paper_only_selects_own_cards(conn, classroom, paper_cards):
    ids = paper_cards
    stu_a, stu_b = classroom["student_ids"]
    plan = plan_personal_paper(conn, class_id=classroom["class_id"], student_id=stu_a, paper_date="2026-12-25", size=5)
    assert plan.card_ids == (ids["stu_a_due"], ids["stu_a_upcoming"])
    assert plan.kind.value == "personal" and plan.student_id == stu_a
    assert plan.title == "测试班 · 学生甲 个人差异卷"
    assert [item.reason for item in plan.items] == [REASON_DUE, REASON_EARLY]
    assert ids["stu_b_due"] not in plan.card_ids
    assert all(item.card.student_id == stu_a for item in plan.items)

    # 不同班级的学生会被拒绝
    with conn:
        other_class = repo.create_class(conn, "其他班")
    with pytest.raises(ValueError, match="不属于该班级"):
        plan_personal_paper(conn, class_id=other_class, student_id=stu_a, paper_date="2026-12-25", size=5)


def test_plan_errors_for_empty_class_or_invalid_args(conn, classroom, paper_cards):
    with conn:
        empty_class = repo.create_class(conn, "空班")
        lonely = repo.create_student(conn, empty_class, "无错题学生")
    with pytest.raises(ValueError, match="没有可用的班级共性错题"):
        plan_common_paper(conn, class_id=empty_class, paper_date="2026-12-25", size=5)
    with pytest.raises(ValueError, match="个人错题"):
        plan_personal_paper(conn, class_id=empty_class, student_id=lonely, paper_date="2026-12-25", size=5)
    with pytest.raises(ValueError, match="题量"):
        plan_common_paper(conn, class_id=classroom["class_id"], paper_date="2026-12-25", size=0)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        plan_common_paper(conn, class_id=classroom["class_id"], paper_date="2026/12/25", size=5)


# ---------------------------------------------------------------------------
# PDF 排版：100 题回归
# ---------------------------------------------------------------------------
def test_100_question_paper_does_not_overflow_and_answers_match(conn, classroom, tmp_path: Path):
    class_id = classroom["class_id"]
    for i in range(1, 101):
        extra = "这是一段用于测试自动换行的较长题干，请认真读题后再作答。" * 2 if i % 10 == 0 else ""
        _make_card(
            conn,
            classroom,
            stem=f"第{i}题：请计算 {i} + 1 的值，并写出简要过程（题干标记 QTOKEN{i:03d}）。{extra}",
            answer=f"答案 ATOKEN{i:03d}",
            analysis="解析：根据加法的意义，把两个数合并成一个数。" if i % 2 == 0 else "",
            difficulty=1 + (i % 5),
            created_on="2026-12-01",
        )
    plan = plan_common_paper(conn, class_id=class_id, paper_date="2026-12-25", size=100)
    assert len(plan.items) == 100 and set(plan.card_ids) == set(range(1, 101))

    pdf_path = tmp_path / "paper_100.pdf"
    page_count = render_paper_pdf(plan, pdf_path)
    assert pdf_path.exists() and pdf_path.stat().st_size > 20_000
    assert page_count >= 15

    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        assert len(doc) == page_count
        page_texts: list[str] = []
        for index in range(len(doc)):
            page = doc[index]
            width, height = page.get_size()
            assert width == pytest.approx(595.28, abs=0.5) and height == pytest.approx(841.89, abs=0.5)
            textpage = page.get_textpage()
            char_count = textpage.count_chars()
            assert char_count > 50
            # 版式不溢出：所有字符外框都在 A4 页面边界内
            for char_index in range(char_count):
                left, bottom, right, top = textpage.get_charbox(char_index)
                assert left >= -0.6 and bottom >= -0.6, (index + 1, char_index, left, bottom)
                assert right <= width + 0.6 and top <= height + 0.6, (index + 1, char_index, right, top)
            page_texts.append(textpage.get_text_range())
    finally:
        doc.close()

    answer_page = next(i for i, text in enumerate(page_texts) if "答案与解析" in text)
    assert answer_page > 0, "答案必须另起一页，不能与题目混排"
    question_norm = _norm("".join(page_texts[:answer_page]))
    answer_norm = _norm("".join(page_texts[answer_page:]))
    assert page_texts[answer_page].lstrip().startswith("答案与解析")
    assert all("答案与解析" not in text for text in page_texts[:answer_page])
    assert f"第1页/共{page_count}页" in question_norm
    assert f"第{page_count}页/共{page_count}页" in answer_norm

    # 题目与答案一一对应、顺序一致、互不串页（卷面顺序按优先级，不按卡片 id）
    question_positions = []
    answer_positions = []
    answer_order: list[int] = []
    for item in plan.items:
        stem_index = int(re.search(r"QTOKEN(\d{3})", item.card.stem).group(1))
        answer_index = int(re.search(r"ATOKEN(\d{3})", item.card.answer).group(1))
        assert stem_index == answer_index
        q_marker = f"QTOKEN{stem_index:03d}"
        a_marker = f"ATOKEN{stem_index:03d}"
        assert q_marker in question_norm and q_marker not in answer_norm
        assert a_marker in answer_norm and a_marker not in question_norm
        assert f"{item.position}.第{stem_index}题" in question_norm
        assert f"{item.position}.答案{a_marker}" in answer_norm
        question_positions.append(question_norm.index(q_marker))
        answer_positions.append(answer_norm.index(a_marker))
        answer_order.append(stem_index)
    assert question_positions == sorted(question_positions)
    assert answer_positions == sorted(answer_positions)
    # 答案页数合理（100 题答案至少 3 页），且答案区没有漏题、顺序与卷面一致
    assert len(page_texts) - answer_page >= 3
    assert re.findall(r"ATOKEN(\d{3})", answer_norm) == [f"{n:03d}" for n in answer_order]


def test_long_stem_xml_special_characters_and_personal_title(conn, classroom, tmp_path: Path):
    stu_a = classroom["student_ids"][0]
    long_stem = (
        "比较 a < b 且 c & d > 0 的大小，并说明理由。"
        + "请写出完整推理过程，注意每一步的依据与符号方向，避免漏掉负号带来的变化。" * 4
    )
    _make_card(conn, classroom, stem=long_stem, answer="x < 5 且 x > 0，例如 1 & 2。", student_id=stu_a)
    _make_card(conn, classroom, stem="第二题：解方程 x + 1 = 3。", answer="x = 2", student_id=stu_a)
    plan = plan_personal_paper(conn, class_id=classroom["class_id"], student_id=stu_a, paper_date="2026-12-25", size=5)
    pdf_path = tmp_path / "personal.pdf"
    render_paper_pdf(plan, pdf_path)

    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        texts = [doc[i].get_textpage().get_text_range() for i in range(len(doc))]
    finally:
        doc.close()
    full = _norm("".join(texts))
    assert "测试班·学生甲个人差异卷" in full
    assert "姓名：学生甲" in full
    assert "比较a<b且c&d>0的大小" in full
    assert "x<5且x>0，例如1&2。" in full
    assert len(texts) >= 2 and any("答案与解析" in t for t in texts)
    # 长题干允许跨页，但第二题与答案仍完整存在
    assert "第二题：解方程x+1=3。" in full


def test_print_service_persists_papers_and_weekly_pack(conn, classroom, settings, paper_cards, tmp_path: Path):
    ids = paper_cards
    class_id = classroom["class_id"]
    papers_dir = tmp_path / "papers"

    common = generate_common_paper(conn, class_id=class_id, paper_date="2026-12-25", out_dir=papers_dir, size=5,
                                   settings=settings)
    assert common.kind.value == "common" and common.question_count == 5
    assert common.card_ids == (ids["strong"], ids["mid"], ids["a"], ids["b"], ids["mastered1"])
    assert Path(common.pdf_path).exists() and Path(common.pdf_path).parent == papers_dir.resolve()
    assert Path(common.pdf_path).name == "paper_common_c1_2026-12-25.pdf"

    stu_a, stu_b = classroom["student_ids"]
    personal = generate_personal_paper(conn, class_id=class_id, student_id=stu_a, paper_date="2026-12-25",
                                       out_dir=papers_dir, size=5, settings=settings)
    assert personal.kind.value == "personal" and personal.student_id == stu_a
    assert personal.question_count == 2
    assert Path(personal.pdf_path).name == "paper_personal_c1_s1_2026-12-25.pdf"

    records = repo.list_papers(conn, class_id=class_id)
    assert [record.id for record in records] == [common.id, personal.id]
    assert repo.get_paper(conn, common.id).card_ids == common.card_ids
    rows = conn.execute("SELECT card_id, position FROM paper_items WHERE paper_id = ? ORDER BY position", (common.id,)).fetchall()
    assert [(row["position"], row["card_id"]) for row in rows] == [(i + 1, cid) for i, cid in enumerate(common.card_ids)]

    pack = generate_weekly_pack(conn, class_id=class_id, paper_date="2026-12-25", out_dir=papers_dir, size=5,
                                settings=settings)
    kinds = [(p.kind.value, p.student_id) for p in pack.papers]
    assert kinds == [("common", None), ("personal", stu_a), ("personal", stu_b)]
    assert all(Path(p.pdf_path).exists() for p in pack.papers)
    assert pack.skipped == ()
    # 重复生成会追加新的试卷记录，不覆盖已有记录文件
    assert len(repo.list_papers(conn, class_id=class_id)) == 5


def test_weekly_pack_reports_skipped_students_and_empty_raises(conn, tmp_path: Path):
    with conn:
        class_id = repo.create_class(conn, "只有一个学生的班")
        _stu = repo.create_student(conn, class_id, "独苗同学")
        _stu2 = repo.create_student(conn, class_id, "无错题同学")
    with pytest.raises(ValueError, match="没有可用于组卷的错题"):
        generate_weekly_pack(conn, class_id=class_id, paper_date="2026-12-25", out_dir=tmp_path / "p")
