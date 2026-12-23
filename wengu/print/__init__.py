"""组卷与排版模块（D 角色）：选卡计划、A4 PDF 渲染与打卷服务。"""

from .fonts import register_fonts
from .layout import PaperPlan, PlannedItem, plan_common_paper, plan_personal_paper
from .paper import render_paper_pdf
from .service import WeeklyPack, generate_common_paper, generate_personal_paper, generate_weekly_pack

__all__ = [
    "PaperPlan",
    "PlannedItem",
    "WeeklyPack",
    "generate_common_paper",
    "generate_personal_paper",
    "generate_weekly_pack",
    "plan_common_paper",
    "plan_personal_paper",
    "register_fonts",
    "render_paper_pdf",
]
