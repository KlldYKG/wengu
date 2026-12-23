"""极简学情报告（教师用）：按知识点统计班级错误分布（一页表格，不含学生排名）。

统计口径：
- 只统计 active 错题卡片，且录入日期 <= as_of；
- 知识点分布按每张卡的“主知识点”归组（未标注的归入「未标注知识点」），占比之和为 100%；
- 复习次数 / 答错次数来自教师录入的 review 记录（可按 start~as_of 限定日期范围）；
- 报告只出现班级层面的汇总与知识点路径，不出现任何学生个人成绩或排名。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from ..cards.repository import get_class, list_cards
from ..db import normalize_iso_date, today_iso
from ..models import CAUSE_DESCRIPTIONS, UNLABELED_POINT_PATH, Card, Cause
from ..print.fonts import register_fonts

_INK = colors.HexColor("#1f2328")
_MUTED = colors.HexColor("#5b6470")
_HEADER_BG = colors.HexColor("#334155")
_ZEBRA = colors.HexColor("#f3f5f8")
_GRID = colors.HexColor("#d3d8de")
_ACCENT_BG = colors.HexColor("#f1f5f9")

CAUSE_ORDER: list[Cause] = [
    Cause.KNOWLEDGE_GAP,
    Cause.MISREAD,
    Cause.CALCULATION,
    Cause.EXPRESSION,
]

CAUSE_TEACHING_TIPS: dict[Cause, str] = {
    Cause.KNOWLEDGE_GAP: "建议先回到概念与例题重新讲解，再安排同类基础题巩固。",
    Cause.MISREAD: "建议讲评时训练圈画关键词、复述题意，并对比易混淆的设问方式。",
    Cause.CALCULATION: "建议安排短时计算专项练习，并要求写出检验或估算步骤。",
    Cause.EXPRESSION: "建议展示规范作答样例，明确步骤、单位与书写格式要求。",
}

MAX_PDF_POINT_ROWS = 12


@dataclass(frozen=True)
class PointStat:
    path: str
    card_count: int
    card_share: float
    review_count: int
    wrong_count: int
    wrong_rate: float | None
    top_cause: str

    @property
    def name(self) -> str:
        return self.path.split("/")[-1]


@dataclass(frozen=True)
class CauseStat:
    cause: Cause
    count: int
    share: float

    @property
    def label(self) -> str:
        return self.cause.label


@dataclass(frozen=True)
class ClassReport:
    class_id: int
    class_name: str
    as_of: str
    period_start: str | None
    total_cards: int
    common_cards: int
    personal_cards: int
    unlabeled_cards: int
    involved_students: int
    total_reviews: int
    wrong_reviews: int
    wrong_rate: float | None
    points: tuple[PointStat, ...]
    causes: tuple[CauseStat, ...]
    summary_line: str
    tips: tuple[str, ...]
    note: str

    @property
    def top_point(self) -> PointStat | None:
        return self.points[0] if self.points else None

    @property
    def top_cause(self) -> CauseStat | None:
        return self.causes[0] if self.causes else None

    def to_dict(self) -> dict:
        data = asdict(self)
        data["points"] = [asdict(p) for p in self.points]
        data["causes"] = [
            {"cause": c.cause.value, "label": c.label, "count": c.count, "share": c.share} for c in self.causes
        ]
        return data


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def _rate_text(rate: float | None) -> str:
    return "—" if rate is None else _pct(rate)


def _dominant_cause(cards: list[Card]) -> str:
    counts = Counter(card.cause for card in cards)
    if not counts:
        return "—"
    order = {cause: index for index, cause in enumerate(CAUSE_ORDER)}
    best = min(counts.items(), key=lambda item: (-item[1], order[item[0]]))[0]
    return best.label


def build_class_report(
    conn,
    *,
    class_id: int,
    as_of: str | None = None,
    start: str | None = None,
) -> ClassReport:
    """计算班级学情汇总。所有日期由参数传入（默认取系统当天）。"""
    classroom = get_class(conn, class_id)
    as_of_iso = normalize_iso_date(as_of or today_iso(), "as_of")
    start_iso = normalize_iso_date(start, "start") if start else None

    cards = list_cards(conn, class_id=class_id, status="active", created_on_or_before=as_of_iso)
    total_cards = len(cards)
    common_cards = sum(1 for card in cards if card.student_id is None)
    personal_cards = total_cards - common_cards
    unlabeled_cards = sum(1 for card in cards if card.primary_point is None)
    involved_students = len({card.student_id for card in cards if card.student_id is not None})

    if start_iso:
        review_rows = conn.execute(
            """
            SELECT r.card_id, r.grade FROM reviews r
            JOIN cards c ON c.id = r.card_id
            WHERE c.class_id = ? AND c.status = 'active' AND r.reviewed_on <= ? AND r.reviewed_on >= ?
            """,
            (int(class_id), as_of_iso, start_iso),
        ).fetchall()
    else:
        review_rows = conn.execute(
            """
            SELECT r.card_id, r.grade FROM reviews r
            JOIN cards c ON c.id = r.card_id
            WHERE c.class_id = ? AND c.status = 'active' AND r.reviewed_on <= ?
            """,
            (int(class_id), as_of_iso),
        ).fetchall()
    total_reviews = len(review_rows)
    wrong_reviews = sum(1 for row in review_rows if row["grade"] == "incorrect")
    wrong_rate = (wrong_reviews / total_reviews) if total_reviews else None

    reviews_by_card: dict[int, list[str]] = {}
    for row in review_rows:
        reviews_by_card.setdefault(int(row["card_id"]), []).append(row["grade"])

    groups: dict[str, list[Card]] = {}
    for card in cards:
        path = card.primary_point.path if card.primary_point else UNLABELED_POINT_PATH
        groups.setdefault(path, []).append(card)

    point_stats: list[PointStat] = []
    for path, group_cards in groups.items():
        review_count = 0
        wrong_count = 0
        for card in group_cards:
            grades = reviews_by_card.get(card.id, [])
            review_count += len(grades)
            wrong_count += sum(1 for g in grades if g == "incorrect")
        point_stats.append(
            PointStat(
                path=path,
                card_count=len(group_cards),
                card_share=(len(group_cards) / total_cards) if total_cards else 0.0,
                review_count=review_count,
                wrong_count=wrong_count,
                wrong_rate=(wrong_count / review_count) if review_count else None,
                top_cause=_dominant_cause(group_cards),
            )
        )
    point_stats.sort(
        key=lambda p: (-p.card_count, -(p.wrong_rate if p.wrong_rate is not None else -1.0), p.path)
    )

    cause_counts = Counter(card.cause for card in cards)
    cause_order = {cause: index for index, cause in enumerate(CAUSE_ORDER)}
    causes = [
        CauseStat(cause=cause, count=count, share=count / total_cards)
        for cause, count in sorted(cause_counts.items(), key=lambda item: (-item[1], cause_order[item[0]]))
    ]

    if total_cards == 0:
        summary_line = "截至统计日，班级还没有录入错题。请先完成扫描录入与人工校对。"
        tips: list[str] = ["暂无错题数据，无法生成教学建议。"]
    else:
        review_part = (
            f"教师已录入 {total_reviews} 条复习结果，其中答错 {wrong_reviews} 条（错误率 {_pct(wrong_rate)}）。"
            if total_reviews
            else "尚未录入复习结果，复习错误率暂缺。"
        )
        summary_line = (
            f"错题共 {total_cards} 题（班级共性 {common_cards} 题 / 个人 {personal_cards} 题），"
            f"涉及 {involved_students} 名学生。{review_part}"
        )
        top_point = point_stats[0]
        if top_point.path == UNLABELED_POINT_PATH:
            point_tip = (
                f"有 {top_point.card_count} 题尚未标注知识点（占 {_pct(top_point.card_share)}），"
                "建议校对时补全知识点标签，以便准确判断讲评重点。"
            )
        else:
            rate_part = (
                f"，该知识点复习错误率为 {_pct(top_point.wrong_rate)}" if top_point.wrong_rate is not None else ""
            )
            point_tip = (
                f"错题最集中的知识点是「{top_point.path}」（{top_point.card_count} 题，"
                f"占 {_pct(top_point.card_share)}{rate_part}）。建议下周讲评优先安排这一知识点，"
                "并配套 2~3 道变式题。"
            )
        tips = [point_tip]
        if causes:
            top_cause = causes[0]
            tips.append(
                f"班级层面最常见的错因是「{top_cause.cause.label}」（{top_cause.count} 题，占 {_pct(top_cause.share)}）。"
                + CAUSE_TEACHING_TIPS[top_cause.cause]
            )

    period_text = f"{start_iso} 至 {as_of_iso}" if start_iso else f"截至 {as_of_iso}"
    note = "本报告仅按知识点汇总班级共性情况，不包含学生排名或个人成绩对比。数据由本机生成，不会上传网络。"
    return ClassReport(
        class_id=int(class_id),
        class_name=classroom.name,
        as_of=as_of_iso,
        period_start=start_iso,
        total_cards=total_cards,
        common_cards=common_cards,
        personal_cards=personal_cards,
        unlabeled_cards=unlabeled_cards,
        involved_students=involved_students,
        total_reviews=total_reviews,
        wrong_reviews=wrong_reviews,
        wrong_rate=wrong_rate,
        points=tuple(point_stats),
        causes=tuple(causes),
        summary_line=summary_line,
        tips=tuple(tips),
        note=f"{note}（统计范围：{period_text}）",
    )


def render_report_markdown(report: ClassReport) -> str:
    lines: list[str] = []
    lines.append(f"# 班级学情报告（教师用）· {report.class_name}")
    lines.append("")
    lines.append(f"- 统计日期：{report.as_of}" + (f"（区间起点 {report.period_start}）" if report.period_start else ""))
    lines.append(f"- {report.summary_line}")
    lines.append("")
    lines.append("## 一、知识点错误分布")
    lines.append("")
    if report.points:
        lines.append("| 知识点 | 错题数 | 错题占比 | 复习次数 | 答错次数 | 复习错误率 | 主要错因 |")
        lines.append("|---|---:|---:|---:|---:|---:|---|")
        for point in report.points:
            lines.append(
                f"| {point.path} | {point.card_count} | {_pct(point.card_share)} | {point.review_count} | "
                f"{point.wrong_count} | {_rate_text(point.wrong_rate)} | {point.top_cause} |"
            )
    else:
        lines.append("暂无错题数据。")
    lines.append("")
    lines.append("## 二、错因分布")
    lines.append("")
    if report.causes:
        lines.append("| 错因 | 错题数 | 占比 | 说明 |")
        lines.append("|---|---:|---:|---|")
        for cause_stat in report.causes:
            lines.append(
                f"| {cause_stat.label} | {cause_stat.count} | {_pct(cause_stat.share)} | "
                f"{CAUSE_DESCRIPTIONS[cause_stat.cause.value]} |"
            )
    else:
        lines.append("暂无错因数据。")
    lines.append("")
    lines.append("## 三、教学建议")
    lines.append("")
    for tip in report.tips:
        lines.append(f"- {tip}")
    lines.append("")
    lines.append(f"> {report.note}")
    lines.append("")
    return "\n".join(lines)


def _styles(font_regular: str, font_bold: str) -> dict[str, ParagraphStyle]:
    return {
        "title": ParagraphStyle(
            "ReportTitle", fontName=font_bold, fontSize=16, leading=22, alignment=TA_CENTER, textColor=_INK
        ),
        "meta": ParagraphStyle(
            "ReportMeta", fontName=font_regular, fontSize=9.5, leading=14, alignment=TA_CENTER, textColor=_MUTED
        ),
        "h2": ParagraphStyle(
            "ReportH2", fontName=font_bold, fontSize=11.5, leading=16, alignment=TA_LEFT, textColor=_INK,
            spaceBefore=3 * mm, spaceAfter=1.8 * mm,
        ),
        "body": ParagraphStyle(
            "ReportBody", fontName=font_regular, fontSize=9.6, leading=15.5, alignment=TA_LEFT, textColor=_INK,
            wordWrap="CJK",
        ),
        "cell": ParagraphStyle(
            "ReportCell", fontName=font_regular, fontSize=8.6, leading=12, alignment=TA_LEFT, textColor=_INK,
            wordWrap="CJK",
        ),
        "cell_center": ParagraphStyle(
            "ReportCellCenter", fontName=font_regular, fontSize=8.6, leading=12, alignment=TA_CENTER, textColor=_INK
        ),
        "head": ParagraphStyle(
            "ReportHead", fontName=font_bold, fontSize=8.8, leading=12, alignment=TA_CENTER, textColor=colors.white
        ),
        "note": ParagraphStyle(
            "ReportNote", fontName=font_regular, fontSize=8, leading=12, alignment=TA_LEFT, textColor=_MUTED,
            wordWrap="CJK",
        ),
    }


def _pdf_point_rows(report: ClassReport, style_cell: ParagraphStyle, style_center: ParagraphStyle, style_head: ParagraphStyle) -> list[list]:
    header = [
        Paragraph("知识点", style_head),
        Paragraph("错题数", style_head),
        Paragraph("错题占比", style_head),
        Paragraph("复习次数", style_head),
        Paragraph("答错次数", style_head),
        Paragraph("复习错误率", style_head),
        Paragraph("主要错因", style_head),
    ]
    rows: list[list] = [header]
    shown = report.points[:MAX_PDF_POINT_ROWS]
    rest = report.points[MAX_PDF_POINT_ROWS:]
    for point in shown:
        rows.append(
            [
                Paragraph(escape(point.path), style_cell),
                Paragraph(str(point.card_count), style_center),
                Paragraph(_pct(point.card_share), style_center),
                Paragraph(str(point.review_count), style_center),
                Paragraph(str(point.wrong_count), style_center),
                Paragraph(_rate_text(point.wrong_rate), style_center),
                Paragraph(escape(point.top_cause), style_center),
            ]
        )
    if rest:
        rest_cards = sum(p.card_count for p in rest)
        rest_reviews = sum(p.review_count for p in rest)
        rest_wrong = sum(p.wrong_count for p in rest)
        rows.append(
            [
                Paragraph(f"其他 {len(rest)} 个知识点", style_cell),
                Paragraph(str(rest_cards), style_center),
                Paragraph(_pct(rest_cards / report.total_cards) if report.total_cards else "—", style_center),
                Paragraph(str(rest_reviews), style_center),
                Paragraph(str(rest_wrong), style_center),
                Paragraph(_rate_text(rest_wrong / rest_reviews) if rest_reviews else "—", style_center),
                Paragraph("—", style_center),
            ]
        )
    return rows


def _table_style(header_rows: int = 1) -> TableStyle:
    return TableStyle(
        [
            ("BACKGROUND", (0, 0), (-1, header_rows - 1), _HEADER_BG),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("GRID", (0, 0), (-1, -1), 0.4, _GRID),
            ("ROWBACKGROUNDS", (0, header_rows), (-1, -1), [colors.white, _ZEBRA]),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 3.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ]
    )


def render_report_pdf(
    report: ClassReport,
    out_path: str | Path,
    *,
    font_path: str | Path | None = None,
) -> int:
    """渲染一页 A4 学情报告 PDF，返回总页数（设计目标为 1 页）。"""
    fonts = register_fonts(font_path)
    styles = _styles(fonts.regular, fonts.bold)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    doc = SimpleDocTemplate(
        str(out),
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=15 * mm,
        bottomMargin=16 * mm,
        title=f"班级学情报告 · {report.class_name}",
        author="温故 WenGu",
        subject="按知识点汇总的班级学情报告（不含学生排名）",
    )
    story: list = []
    story.append(Paragraph(escape("班级学情报告（教师用）"), styles["title"]))
    story.append(Spacer(1, 1.2 * mm))
    story.append(Paragraph(escape(f"{report.class_name} · 统计截至 {report.as_of}"), styles["meta"]))
    story.append(Spacer(1, 3.5 * mm))

    summary_table = Table([[Paragraph(escape(report.summary_line), styles["body"])]], colWidths=[178 * mm])
    summary_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), _ACCENT_BG),
                ("BOX", (0, 0), (-1, -1), 0.4, _GRID),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(summary_table)

    story.append(Paragraph("一、知识点错误分布", styles["h2"]))
    if report.points:
        point_rows = _pdf_point_rows(report, styles["cell"], styles["cell_center"], styles["head"])
        point_table = Table(
            point_rows,
            colWidths=[66 * mm, 15 * mm, 17 * mm, 17 * mm, 17 * mm, 20 * mm, 26 * mm],
            repeatRows=1,
            hAlign="LEFT",
        )
        point_table.setStyle(_table_style())
        story.append(point_table)
    else:
        story.append(Paragraph("暂无错题数据。", styles["body"]))

    story.append(Paragraph("二、错因分布", styles["h2"]))
    if report.causes:
        cause_rows: list[list] = [
            [
                Paragraph("错因", styles["head"]),
                Paragraph("错题数", styles["head"]),
                Paragraph("占比", styles["head"]),
                Paragraph("通俗说明", styles["head"]),
            ]
        ]
        for cause_stat in report.causes:
            cause_rows.append(
                [
                    Paragraph(escape(cause_stat.label), styles["cell"]),
                    Paragraph(str(cause_stat.count), styles["cell_center"]),
                    Paragraph(_pct(cause_stat.share), styles["cell_center"]),
                    Paragraph(escape(CAUSE_DESCRIPTIONS[cause_stat.cause.value]), styles["cell"]),
                ]
            )
        cause_table = Table(cause_rows, colWidths=[32 * mm, 18 * mm, 18 * mm, 110 * mm], hAlign="LEFT")
        cause_table.setStyle(_table_style())
        story.append(cause_table)
    else:
        story.append(Paragraph("暂无错因数据。", styles["body"]))

    story.append(Paragraph("三、教学建议", styles["h2"]))
    for index, tip in enumerate(report.tips, start=1):
        story.append(Paragraph(escape(f"{index}. {tip}"), styles["body"]))
        story.append(Spacer(1, 1.2 * mm))

    story.append(Spacer(1, 3.0 * mm))
    story.append(Paragraph(escape(report.note), styles["note"]))
    doc.build(story)
    return int(doc.page)


@dataclass(frozen=True)
class ReportArtifacts:
    pdf_path: Path
    md_path: Path
    report: ClassReport
    page_count: int


def generate_class_report(
    conn,
    *,
    class_id: int,
    out_dir: str | Path,
    as_of: str | None = None,
    start: str | None = None,
    font_path: str | Path | None = None,
) -> ReportArtifacts:
    """生成学情报告 PDF + Markdown 两个文件。"""
    report = build_class_report(conn, class_id=class_id, as_of=as_of, start=start)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"report_class{class_id}_{report.as_of}"
    pdf_path = out / f"{stem}.pdf"
    md_path = out / f"{stem}.md"
    page_count = render_report_pdf(report, pdf_path, font_path=font_path)
    md_path.write_text(render_report_markdown(report), encoding="utf-8")
    return ReportArtifacts(pdf_path=pdf_path, md_path=md_path, report=report, page_count=page_count)
