"""学情报告测试：统计口径、无学生排名、一页 PDF、超过 12 个知识点的合并。"""

from __future__ import annotations

from pathlib import Path

import pypdfium2 as pdfium
import pytest

from wengu.cards import repository as repo
from wengu.cards.tags import ensure_point
from wengu.reports.knowledge import (
    CAUSE_TEACHING_TIPS,
    MAX_PDF_POINT_ROWS,
    build_class_report,
    generate_class_report,
    render_report_markdown,
    render_report_pdf,
)
from wengu.scheduler.service import grade_batch


@pytest.fixture
def report_data(conn, classroom):
    class_id = classroom["class_id"]
    stu_a, stu_b = classroom["student_ids"]
    points = classroom["points"]

    def make(stem, point_path=None, *, cause="calculation", student_id=None, created_on="2026-12-01"):
        kp_ids = [points[point_path]] if point_path else []
        with conn:
            return repo.create_card(
                conn, class_id=class_id, stem=stem, answer="答案", cause=cause,
                knowledge_point_ids=kp_ids, student_id=student_id, created_on=created_on,
            )

    c1 = make("共性题一", "数学/数与代数/有理数运算", cause="calculation", created_on="2026-12-01")
    c2 = make("共性题二", "数学/数与代数/一元一次方程", cause="knowledge_gap", created_on="2026-12-02")
    c3 = make("甲的个人题", "数学/数与代数/一元一次方程", cause="knowledge_gap", student_id=stu_a, created_on="2026-12-03")
    c4 = make("乙的未标注题", None, cause="expression", student_id=stu_b, created_on="2026-12-04")
    archived = make("已归档题", "数学/数与代数/有理数运算", created_on="2026-12-01")
    with conn:
        # 模拟“先复习、后归档”：归档后其历史复习记录也不应进入班级报告
        conn.execute(
            """
            INSERT INTO reviews(card_id, reviewed_on, grade, quality, interval_after, due_after, ef_after, created_at)
            VALUES(?, '2026-12-17', 'incorrect', 2, 1, '2026-12-18', 2.18, '2026-12-17T00:00:00+00:00')
            """,
            (archived,),
        )
        repo.archive_card(conn, archived)
    grade_batch(conn, [(c1, "correct"), (c2, "correct")], "2026-12-10")
    grade_batch(conn, [(c3, "incorrect")], "2026-12-12")
    grade_batch(conn, [(c1, "incorrect")], "2026-12-17")
    return {"class_id": class_id, "students": (stu_a, stu_b), "card_ids": (c1, c2, c3, c4, archived)}


def test_report_statistics_match_database(conn, report_data):
    report = build_class_report(conn, class_id=report_data["class_id"], as_of="2026-12-25")
    assert report.class_name == "测试班" and report.as_of == "2026-12-25"
    # 已归档卡片及其复习记录均不统计
    assert (report.total_cards, report.common_cards, report.personal_cards) == (4, 2, 2)
    assert report.unlabeled_cards == 1
    assert report.involved_students == 2
    assert (report.total_reviews, report.wrong_reviews) == (4, 2)
    assert report.wrong_rate == pytest.approx(0.5)
    assert report.summary_line == (
        "错题共 4 题（班级共性 2 题 / 个人 2 题），涉及 2 名学生。"
        "教师已录入 4 条复习结果，其中答错 2 条（错误率 50.0%）。"
    )

    # 按主知识点归组，占比之和为 100%
    assert [p.path for p in report.points] == [
        "数学/数与代数/一元一次方程",
        "数学/数与代数/有理数运算",
        "未标注知识点",
    ]
    assert sum(p.card_share for p in report.points) == pytest.approx(1.0)
    first, second, third = report.points
    assert (first.card_count, first.card_share, first.review_count, first.wrong_count) == (2, 0.5, 2, 1)
    assert first.wrong_rate == pytest.approx(0.5) and first.top_cause == "知识没掌握"
    assert (second.card_count, second.card_share) == (1, 0.25)
    assert (second.review_count, second.wrong_count) == (2, 1)
    assert second.top_cause == "计算错误"
    assert (third.review_count, third.wrong_count, third.wrong_rate) == (0, 0, None)
    assert third.top_cause == "表达不规范"
    assert report.top_point == first

    # 错因分布：按题数降序，同数按错因固定顺序
    assert [(c.cause.value, c.count, c.share) for c in report.causes] == [
        ("knowledge_gap", 2, 0.5),
        ("calculation", 1, 0.25),
        ("expression", 1, 0.25),
    ]
    assert report.top_cause.cause.value == "knowledge_gap"

    # 教学建议：知识点建议 + 错因建议
    assert len(report.tips) == 2
    assert "数学/数与代数/一元一次方程" in report.tips[0]
    assert "占 50.0%" in report.tips[0]
    assert "知识没掌握" in report.tips[1]
    assert CAUSE_TEACHING_TIPS[report.top_cause.cause] in report.tips[1]


def test_report_date_filters(conn, report_data):
    class_id = report_data["class_id"]
    # 复习记录起始日期过滤（12-15 之后只剩 c1 的一次答错）
    late = build_class_report(conn, class_id=class_id, as_of="2026-12-25", start="2026-12-15")
    assert (late.total_reviews, late.wrong_reviews) == (1, 1)
    assert late.wrong_rate == pytest.approx(1.0)
    assert late.period_start == "2026-12-15"
    assert "2026-12-15 至 2026-12-25" in late.note

    # 截止日过滤：12-02 时只有前两天录入的两张共性卡
    early = build_class_report(conn, class_id=class_id, as_of="2026-12-02")
    assert (early.total_cards, early.common_cards, early.personal_cards) == (2, 2, 0)
    assert early.total_reviews == 0 and early.wrong_rate is None
    assert "尚未录入复习结果" in early.summary_line

    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        build_class_report(conn, class_id=class_id, as_of="2026/12/25")
    with pytest.raises(ValueError, match="班级不存在"):
        build_class_report(conn, class_id=99999, as_of="2026-12-25")


def test_markdown_and_pdf_exclude_student_names_and_ranking(conn, report_data, tmp_path: Path):
    artifacts = generate_class_report(conn, class_id=report_data["class_id"], out_dir=tmp_path, as_of="2026-12-25")
    assert artifacts.page_count == 1
    assert artifacts.pdf_path.exists() and artifacts.md_path.exists()
    assert artifacts.pdf_path.name == "report_class1_2026-12-25.pdf"

    markdown = artifacts.md_path.read_text(encoding="utf-8")
    for forbidden in ("学生甲", "学生乙", "排名："):
        assert forbidden not in markdown
    assert "不包含学生排名" in markdown
    assert "## 一、知识点错误分布" in markdown
    assert "## 二、错因分布" in markdown
    assert "## 三、教学建议" in markdown
    assert "| 知识点 | 错题数 | 错题占比 | 复习次数 | 答错次数 | 复习错误率 | 主要错因 |" in markdown
    assert "| 数学/数与代数/一元一次方程 | 2 | 50.0% | 2 | 1 | 50.0% | 知识没掌握 |" in markdown
    assert "| 未标注知识点 | 1 | 25.0% | 0 | 0 | — | 表达不规范 |" in markdown

    doc = pdfium.PdfDocument(str(artifacts.pdf_path))
    try:
        assert len(doc) == 1
        page = doc[0]
        width, height = page.get_size()
        assert width == pytest.approx(595.28, abs=0.5) and height == pytest.approx(841.89, abs=0.5)
        textpage = page.get_textpage()
        pdf_text = textpage.get_text_range()
        for char_index in range(textpage.count_chars()):
            left, bottom, right, top = textpage.get_charbox(char_index)
            assert left >= -0.6 and bottom >= -0.6 and right <= width + 0.6 and top <= height + 0.6
    finally:
        doc.close()
    normalized = "".join(pdf_text.split())
    assert "班级学情报告（教师用）" in normalized
    assert "一、知识点错误分布" in normalized and "二、错因分布" in normalized and "三、教学建议" in normalized
    assert "数学/数与代数/一元一次方程" in normalized
    assert "未标注知识点" in normalized
    assert "不包含学生排名" in normalized
    assert "学生甲" not in normalized and "学生乙" not in normalized

    # 纯 Markdown 渲染与报告对象一致
    md_again = render_report_markdown(artifacts.report)
    assert md_again == markdown


def test_report_merges_extra_points_and_stays_one_page(conn, tmp_path: Path):
    with conn:
        class_id = repo.create_class(conn, "十五知识点班")
        point_ids = [ensure_point(conn, f"数学/专项训练/知识点{i:02d}") for i in range(1, 16)]
        card_ids = []
        for index, point_id in enumerate(point_ids, start=1):
            card_ids.append(
                repo.create_card(
                    conn, class_id=class_id, stem=f"专项题 {index}", answer="答案",
                    cause="knowledge_gap", knowledge_point_ids=[point_id], created_on="2026-12-01",
                )
            )
    grade_batch(conn, [(card_ids[0], "incorrect"), (card_ids[1], "correct")], "2026-12-10")

    report = build_class_report(conn, class_id=class_id, as_of="2026-12-25")
    assert len(report.points) == 15
    assert MAX_PDF_POINT_ROWS == 12
    pdf_path = tmp_path / "many_points.pdf"
    page_count = render_report_pdf(report, pdf_path)
    assert page_count == 1

    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        text = "".join(doc[0].get_textpage().get_text_range().split())
        assert len(doc) == 1
    finally:
        doc.close()
    assert "其他3个知识点" in text
    assert "知识点01" in text  # 按错题数并列时按路径排序，01 在展示前 12 个内
    assert "知识点15" not in text  # 被合并进“其他”


def test_empty_class_report_generates_clean_one_page(conn, tmp_path: Path):
    with conn:
        class_id = repo.create_class(conn, "空班级", "七年级")
    report = build_class_report(conn, class_id=class_id, as_of="2026-12-25")
    assert report.total_cards == 0 and report.points == () and report.causes == ()
    assert "还没有录入错题" in report.summary_line
    assert report.tips == ("暂无错题数据，无法生成教学建议。",)
    assert report.top_point is None and report.top_cause is None
    markdown = render_report_markdown(report)
    assert "暂无错题数据。" in markdown and "暂无错因数据。" in markdown

    pdf_path = tmp_path / "empty.pdf"
    assert render_report_pdf(report, pdf_path) == 1
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        text = "".join(doc[0].get_textpage().get_text_range().split())
    finally:
        doc.close()
    assert "暂无错题数据" in text and "暂无错因数据" in text
