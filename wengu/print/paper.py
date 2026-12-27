"""A4 复习卷 PDF 排版（D 角色）。

版式约定：
- 题目区：卷头（标题、班级/姓名/日期、说明）+ 逐题「题号 + 题干 + 作答留白」；
  每道题作为一个整体（KeepTogether）尽量不跨页；作答留白随题干行数增加并封顶。
- 答案区：另起一页（PageBreak），标题「答案与解析（教师用页）」，每题答案与题号一一对应。
- 页脚：「温故 WenGu · 卷名」+「第 X 页 / 共 Y 页」。
"""

from __future__ import annotations

import math
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as pdfcanvas
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    HRFlowable,
    KeepTogether,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
)

from .. import __version__
from ..config import PaperStyle
from ..models import PaperKind
from .fonts import register_fonts
from .layout import PaperPlan

_INK = colors.HexColor("#1f2328")
_MUTED = colors.HexColor("#6b7280")
_RULE = colors.HexColor("#9ca3af")


def _xml_text(text: str) -> str:
    return escape(str(text or "")).replace("\n", "<br/>")


class _NumberedPaperCanvas(pdfcanvas.Canvas):
    """两遍绘制：先缓存页面状态，保存时统一画页脚并补上总页数。"""

    def __init__(
        self,
        *args,
        footer_left: str = "",
        footer_font: str = "Helvetica",
        footer_left_margin: float = 18 * mm,
        footer_right_margin: float = 18 * mm,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict] = []
        self._footer_left = footer_left
        self._footer_font = footer_font
        self._footer_left_margin = footer_left_margin
        self._footer_right_margin = footer_right_margin

    def showPage(self) -> None:  # noqa: N802 (ReportLab API)
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(total_pages)
            pdfcanvas.Canvas.showPage(self)
        pdfcanvas.Canvas.save(self)

    def _draw_footer(self, total_pages: int) -> None:
        page_width, _ = self._pagesize
        self.saveState()
        self.setFont(self._footer_font, 8.5)
        self.setFillColor(_MUTED)
        self.drawString(self._footer_left_margin, 9.0 * mm, self._footer_left)
        self.drawRightString(
            page_width - self._footer_right_margin,
            9.0 * mm,
            f"第 {self._pageNumber} 页 / 共 {total_pages} 页",
        )
        self.restoreState()


def _build_styles(style: PaperStyle, font_regular: str, font_bold: str) -> dict[str, ParagraphStyle]:
    return {
        "title": ParagraphStyle(
            "WenGuTitle",
            fontName=font_bold,
            fontSize=style.title_size,
            leading=style.title_size * 1.35,
            alignment=TA_CENTER,
            textColor=_INK,
        ),
        "meta": ParagraphStyle(
            "WenGuMeta",
            fontName=font_regular,
            fontSize=style.meta_size,
            leading=style.meta_size * 1.55,
            alignment=TA_CENTER,
            textColor=_INK,
        ),
        "hint": ParagraphStyle(
            "WenGuHint",
            fontName=font_regular,
            fontSize=style.small_size,
            leading=style.small_size * 1.5,
            alignment=TA_LEFT,
            textColor=_MUTED,
        ),
        "question": ParagraphStyle(
            "WenGuQuestion",
            fontName=font_regular,
            fontSize=style.body_size,
            leading=style.body_leading,
            alignment=TA_LEFT,
            textColor=_INK,
            wordWrap="CJK",
        ),
        "answer_heading": ParagraphStyle(
            "WenGuAnswerHeading",
            fontName=font_bold,
            fontSize=style.title_size * 0.9,
            leading=style.title_size * 1.25,
            alignment=TA_LEFT,
            textColor=_INK,
        ),
        "answer_note": ParagraphStyle(
            "WenGuAnswerNote",
            fontName=font_regular,
            fontSize=style.small_size + 1,
            leading=(style.small_size + 1) * 1.5,
            alignment=TA_LEFT,
            textColor=_MUTED,
        ),
        "answer": ParagraphStyle(
            "WenGuAnswer",
            fontName=font_regular,
            fontSize=style.answer_size,
            leading=style.answer_leading,
            alignment=TA_LEFT,
            textColor=_INK,
            wordWrap="CJK",
        ),
        "analysis": ParagraphStyle(
            "WenGuAnalysis",
            fontName=font_regular,
            fontSize=style.answer_size - 1.5,
            leading=style.answer_leading - 2,
            alignment=TA_LEFT,
            textColor=_MUTED,
            wordWrap="CJK",
        ),
    }


def render_paper_pdf(
    plan: PaperPlan,
    out_path: str | Path,
    *,
    style: PaperStyle | None = None,
    font_path: str | Path | None = None,
) -> int:
    """渲染一份复习卷 PDF，返回总页数。"""
    style = style or PaperStyle()
    fonts = register_fonts(font_path)
    styles = _build_styles(style, fonts.regular, fonts.bold)

    page_width, page_height = A4
    margin_lr = style.margin_lr_mm * mm
    margin_top = style.margin_top_mm * mm
    margin_bottom = style.margin_bottom_mm * mm
    frame_width = page_width - 2 * margin_lr
    frame_height = page_height - margin_top - margin_bottom

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    doc = BaseDocTemplate(
        str(out),
        pagesize=A4,
        leftMargin=margin_lr,
        rightMargin=margin_lr,
        topMargin=margin_top,
        bottomMargin=margin_bottom,
        title=plan.title,
        author="温故 WenGu",
        subject="错题复习卷（本地生成）",
        creator=f"温故 WenGu {__version__}",
    )
    frame = Frame(
        margin_lr,
        margin_bottom,
        frame_width,
        frame_height,
        id="paper-frame",
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
    )
    doc.addPageTemplates([PageTemplate(id="paper", frames=[frame])])

    story: list = []
    # ---- 卷头 ----
    story.append(Paragraph(_xml_text(plan.title), styles["title"]))
    story.append(Spacer(1, 2.5 * mm))
    if plan.kind is PaperKind.COMMON:
        meta_text = (
            f"班级：{plan.class_name}　　姓名：______________　　日期：______________"
        )
    else:
        meta_text = (
            f"班级：{plan.class_name}　　姓名：{plan.student_name or ''}　　日期：______________"
        )
    story.append(Paragraph(_xml_text(meta_text), styles["meta"]))
    story.append(Spacer(1, 1.2 * mm))
    info_text = f"组卷日期：{plan.paper_date}　·　共 {len(plan.items)} 题　·　预计用时：______ 分钟"
    story.append(Paragraph(_xml_text(info_text), styles["meta"]))
    story.append(Spacer(1, 1.8 * mm))
    story.append(HRFlowable(width="100%", thickness=0.7, color=_RULE, spaceBefore=0, spaceAfter=3.5 * mm))
    story.append(
        Paragraph(
            _xml_text("作答要求：请写出必要的步骤，保持卷面整洁；不会的题先跳过，完成后再回头思考。"),
            styles["hint"],
        )
    )
    story.append(Spacer(1, 3.0 * mm))

    # ---- 题目区：每题「题干 + 作答留白」不拆开 ----
    min_space = style.min_answer_mm * mm
    max_space = style.max_answer_mm * mm
    extra_per_line = style.answer_extra_per_line_mm * mm
    question_style = styles["question"]
    for item in plan.items:
        question = Paragraph(f"{item.position}. {_xml_text(item.card.stem)}", question_style)
        _, para_height = question.wrap(frame_width, frame_height)
        line_count = max(1, int(math.ceil(max(para_height - 0.5, 1.0) / question_style.leading)))
        answer_space = min(max_space, min_space + max(0, line_count - 1) * extra_per_line)
        story.append(KeepTogether([question, Spacer(1, answer_space)]))

    # ---- 答案区：独立成页，题号一一对应 ----
    story.append(PageBreak())
    story.append(Paragraph(_xml_text("答案与解析"), styles["answer_heading"]))
    story.append(Spacer(1, 1.5 * mm))
    story.append(
        Paragraph(
            _xml_text("教师用页 · 请勿在学生作答前发放 · 答案顺序与题目一一对应"),
            styles["answer_note"],
        )
    )
    story.append(HRFlowable(width="100%", thickness=0.7, color=_RULE, spaceBefore=2.5 * mm, spaceAfter=3.5 * mm))
    for item in plan.items:
        blocks: list = [
            Paragraph(
                f"{item.position}. {_xml_text(item.card.answer or '（未填写答案）')}",
                styles["answer"],
            )
        ]
        if item.card.analysis:
            blocks.append(Spacer(1, 1.0 * mm))
            blocks.append(Paragraph(f"解析：{_xml_text(item.card.analysis)}", styles["analysis"]))
        blocks.append(Spacer(1, 3.2 * mm))
        story.append(KeepTogether(blocks))

    footer_left = f"温故 WenGu · {plan.title}"
    doc.build(
        story,
        canvasmaker=lambda *args, **kwargs: _NumberedPaperCanvas(
            *args,
            footer_left=footer_left,
            footer_font=fonts.regular,
            footer_left_margin=margin_lr,
            footer_right_margin=margin_lr,
            **kwargs,
        ),
    )
    return int(doc.page)
