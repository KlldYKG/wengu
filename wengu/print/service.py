"""组卷服务（D 角色）：计划 → 渲染 PDF → 登记到数据库。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..cards.repository import get_class, get_paper, list_cards, list_students, save_paper
from ..config import PaperStyle, Settings
from ..db import normalize_iso_date
from ..models import PaperKind, PaperRecord
from .layout import plan_common_paper, plan_personal_paper
from .paper import render_paper_pdf


@dataclass(frozen=True)
class WeeklyPack:
    papers: tuple[PaperRecord, ...]
    skipped: tuple[dict, ...]


def _paper_filename(kind: PaperKind, class_id: int, paper_date: str, student_id: int | None = None) -> str:
    suffix = f"_s{student_id}" if student_id is not None else ""
    return f"paper_{kind.value}_c{class_id}{suffix}_{paper_date}.pdf"


def _style(settings: Settings | None, style: PaperStyle | None) -> PaperStyle:
    if style is not None:
        return style
    return settings.paper if settings is not None else PaperStyle()


def generate_common_paper(
    conn,
    *,
    class_id: int,
    paper_date: str,
    out_dir: str | Path,
    size: int = 12,
    settings: Settings | None = None,
    style: PaperStyle | None = None,
) -> PaperRecord:
    """生成并登记一份班级共性错题卷。"""
    paper_date_iso = normalize_iso_date(paper_date, "paper_date")
    plan = plan_common_paper(conn, class_id=class_id, paper_date=paper_date_iso, size=size)
    out_path = Path(out_dir) / _paper_filename(PaperKind.COMMON, class_id, paper_date_iso)
    render_paper_pdf(
        plan,
        out_path,
        style=_style(settings, style),
        font_path=settings.font_path if settings is not None else None,
    )
    with conn:
        paper_id = save_paper(
            conn,
            class_id=class_id,
            kind=PaperKind.COMMON,
            student_id=None,
            title=plan.title,
            paper_date=paper_date_iso,
            card_ids=plan.card_ids,
            pdf_path=str(out_path.resolve()),
        )
    return get_paper(conn, paper_id)


def generate_personal_paper(
    conn,
    *,
    class_id: int,
    student_id: int,
    paper_date: str,
    out_dir: str | Path,
    size: int = 12,
    settings: Settings | None = None,
    style: PaperStyle | None = None,
) -> PaperRecord:
    """生成并登记一份学生个人差异卷。"""
    paper_date_iso = normalize_iso_date(paper_date, "paper_date")
    plan = plan_personal_paper(
        conn, class_id=class_id, student_id=student_id, paper_date=paper_date_iso, size=size
    )
    out_path = Path(out_dir) / _paper_filename(PaperKind.PERSONAL, class_id, paper_date_iso, student_id)
    render_paper_pdf(
        plan,
        out_path,
        style=_style(settings, style),
        font_path=settings.font_path if settings is not None else None,
    )
    with conn:
        paper_id = save_paper(
            conn,
            class_id=class_id,
            kind=PaperKind.PERSONAL,
            student_id=student_id,
            title=plan.title,
            paper_date=paper_date_iso,
            card_ids=plan.card_ids,
            pdf_path=str(out_path.resolve()),
        )
    return get_paper(conn, paper_id)


def generate_weekly_pack(
    conn,
    *,
    class_id: int,
    paper_date: str,
    out_dir: str | Path,
    size: int = 12,
    settings: Settings | None = None,
    style: PaperStyle | None = None,
) -> WeeklyPack:
    """一键生成“共性错题卷 + 每位有个人错题学生的个人差异卷”。

    没有个人错题的学生会被跳过（记录在 skipped 中），不会生成空白卷。
    没有任何可组卷的错题时抛出 ValueError。
    """
    paper_date_iso = normalize_iso_date(paper_date, "paper_date")
    get_class(conn, class_id)  # 先校验班级存在，给出明确错误
    papers: list[PaperRecord] = []
    skipped: list[dict] = []

    has_common = bool(list_cards(conn, class_id=class_id, scope="common", status="active"))
    if has_common:
        papers.append(
            generate_common_paper(
                conn,
                class_id=class_id,
                paper_date=paper_date_iso,
                out_dir=out_dir,
                size=size,
                settings=settings,
                style=style,
            )
        )
    else:
        skipped.append({"kind": "common", "student_id": None, "name": "班级共性卷", "reason": "没有班级共性错题"})

    for student in list_students(conn, class_id):
        personal_cards = list_cards(conn, class_id=class_id, scope="personal", student_id=student.id, status="active")
        if not personal_cards:
            skipped.append(
                {"kind": "personal", "student_id": student.id, "name": student.name, "reason": "没有个人错题"}
            )
            continue
        papers.append(
            generate_personal_paper(
                conn,
                class_id=class_id,
                student_id=student.id,
                paper_date=paper_date_iso,
                out_dir=out_dir,
                size=size,
                settings=settings,
                style=style,
            )
        )
    if not papers:
        raise ValueError("该班级没有可用于组卷的错题（共性或个人错题均为空）")
    return WeeklyPack(papers=tuple(papers), skipped=tuple(skipped))
