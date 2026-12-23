"""学情报告模块：按知识点统计班级错误分布（不含学生排名）。"""

from .knowledge import (
    ClassReport,
    ReportArtifacts,
    build_class_report,
    generate_class_report,
    render_report_markdown,
    render_report_pdf,
)

__all__ = [
    "ClassReport",
    "ReportArtifacts",
    "build_class_report",
    "generate_class_report",
    "render_report_markdown",
    "render_report_pdf",
]
