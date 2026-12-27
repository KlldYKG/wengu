"""示例数据与一键端到端演示（`python -m wengu demo`）。

示例班级、学生姓名与全部题目均为项目自编虚构内容，仅用于演示与测试；
通过 ``seed_demo`` 生成的卡片全部走正式业务接口（create_card / grade_batch），
因此示例数据与真实使用的数据结构、调度状态完全一致。
"""

from __future__ import annotations

import json
import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any

from .cards.repository import (
    create_card,
    create_class,
    create_student,
    list_students,
)
from .cards.service import confirm_draft
from .cards.tags import (
    ensure_point,
    import_label_pack,
    list_knowledge_points,
    load_label_pack,
    resolve_point,
)
from .config import Settings
from .db import connect, get_meta, init_db, parse_iso_date, utc_now
from .models import PaperKind
from .pipeline.intake import intake_scan
from .pipeline.metrics import evaluate_corpora
from .print.service import generate_weekly_pack
from .reports.knowledge import generate_class_report
from .scheduler.service import get_schedule, grade_batch
from .scheduler.simulation import run_semester_simulation
from .scheduler.sm2 import apply_review

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CORPORA_DIR = PROJECT_ROOT / "corpora"
SCANS_DIR = CORPORA_DIR / "scans"

# 由 wengu demo 写入输出目录根部的所有权标记：只有带此标记（或空目录）才允许清理重建，
# 避免 `--out` 指向教师已有资料的目录时误删 papers/、reports/ 等文件夹。
DEMO_MARKER_NAME = ".wengu_demo_generated"

DEMO_CLASS_NAME = "七年级(3)班"
DEMO_CLASS_GRADE = "七年级"
# 全部为化名，不对应任何真实学生
DEMO_STUDENTS: tuple[str, ...] = ("林小满", "周知远", "苏念慈", "陈一鸣", "赵清和", "何若溪", "沈星河", "方予安")

# 复习历史模式：
# - always_wrong：连续 4 周答错 → 到期且优先级最高
# - recovered：连续答对 3 次 → 间隔拉长到 8 天，本周到期
# - mastered：连续答对 4 次 → 已掌握，下次在 28 天后（本周不安排，避免过度复习）
# - new：昨天刚录入 → 首次到期
PATTERN_SPECS: dict[str, dict[str, Any]] = {
    "always_wrong": {"created_days_ago": 35, "weeks_ago": [4, 3, 2, 1], "grade": "incorrect"},
    "recovered": {"created_days_ago": 35, "weeks_ago": [4, 3, 2, 1], "grade": "correct"},
    "mastered": {"created_days_ago": 42, "weeks_ago": [5, 4, 3, 2, 1], "grade": "correct"},
    "new": {"created_days_ago": 1, "weeks_ago": [], "grade": None},
}


def _card(
    stem: str,
    answer: str,
    point: str,
    cause: str,
    difficulty: int = 3,
    pattern: str = "new",
    analysis: str = "",
) -> dict[str, Any]:
    return {
        "stem": stem,
        "answer": answer,
        "point": point,
        "cause": cause,
        "difficulty": difficulty,
        "pattern": pattern,
        "analysis": analysis,
    }


COMMON_CARD_SPECS: list[dict[str, Any]] = [
    _card("计算：(-6) + 9 - (-4) = ______。", "7", "数学/数与代数/有理数运算", "calculation", 2, "always_wrong",
          "先化简符号：-6 + 9 + 4 = 7。"),
    _card("计算：(-2) × 3 + (-4) ÷ 2 = ______。", "-8", "数学/数与代数/有理数运算", "calculation", 3, "always_wrong",
          "先乘除后加减：-6 + (-2) = -8。"),
    _card("数轴上与表示 -3 的点距离为 4 的点表示的数是 ______。", "1 或 -7", "数学/数与代数/绝对值与数轴",
          "misread", 3, "always_wrong", "距离为 4 的点可能在 -3 的左右两侧：-3 + 4 = 1，-3 - 4 = -7。"),
    _card("解方程：3x + 2 = x + 10。", "x = 4", "数学/数与代数/一元一次方程", "knowledge_gap", 3, "recovered",
          "移项得 2x = 8，两边同除以 2 得 x = 4。"),
    _card("若 2x - 5 = 7，则 x = ______。", "6", "数学/数与代数/一元一次方程", "calculation", 2, "recovered",
          "移项得 2x = 12，所以 x = 6。"),
    _card("一个角的度数是 35°，它的余角是 ______ 度。", "55", "数学/图形与几何/角的计算", "knowledge_gap", 2, "new",
          "互余两角之和为 90°：90° - 35° = 55°。"),
    _card("化简：5a - 2a + 3b = ______。", "3a + 3b", "数学/数与代数/整式的加减", "calculation", 2, "new",
          "合并同类项：5a - 2a = 3a。"),
    _card("学校买来 40 本练习本，平均分给 x 名同学后还剩 4 本，列方程求 x。", "6x + 4 = 40，解得 x = 6。",
          "数学/数与代数/一元一次方程", "misread", 3, "new", "每人 6 本时 6x + 4 = 40，解得 x = 6。"),
    _card("两条平行线被第三条直线所截，同旁内角互补。若其中一个角为 72°，另一个角为 ______ 度。", "108",
          "数学/图形与几何/平行线的性质", "knowledge_gap", 2, "new", "180° - 72° = 108°。"),
    _card("计算：(-1)²⁰²⁶ + (-1)²⁰²⁵ = ______。", "0", "数学/数与代数/有理数运算", "calculation", 2, "mastered",
          "-1 的偶次幂为 1，奇次幂为 -1，所以 1 + (-1) = 0。"),
    _card("合并同类项：4x² - x² = ______。", "3x²", "数学/数与代数/整式的加减", "calculation", 1, "mastered",
          "系数相减：4 - 1 = 3，字母部分不变。"),
    _card("绝对值等于 5 的数是 ______。", "5 和 -5", "数学/数与代数/绝对值与数轴", "misread", 2, "mastered",
          "到原点距离为 5 的点有两个：5 与 -5。"),
]

PERSONAL_CARD_SPECS: dict[int, list[dict[str, Any]]] = {
    0: [  # 林小满
        _card("解方程：5(x - 2) = 3x + 4。", "x = 7", "数学/数与代数/一元一次方程", "knowledge_gap", 3, "always_wrong",
              "去括号得 5x - 10 = 3x + 4，移项得 2x = 14，x = 7。"),
        _card("计算：(-8) ÷ 2 × (-3) = ______。", "12", "数学/数与代数/有理数运算", "calculation", 3, "new",
              "从左到右依次计算：(-4) × (-3) = 12。"),
        _card("若 |x| = 3，则 x = ______。", "±3", "数学/数与代数/绝对值与数轴", "knowledge_gap", 2, "new",
              "绝对值为 3 的数有两个：3 和 -3。"),
        _card("一个角的补角是它的 3 倍，这个角是 ______ 度。", "45", "数学/图形与几何/角的计算", "knowledge_gap", 4,
              "recovered", "设这个角为 x，则 180 - x = 3x，解得 x = 45。"),
    ],
    1: [  # 周知远
        _card("解方程：4x - 3 = 2x + 7。", "x = 5", "数学/数与代数/一元一次方程", "calculation", 2, "always_wrong",
              "移项得 2x = 10，所以 x = 5。"),
        _card("化简：2(a + 3b) - (a - b) = ______。", "a + 7b", "数学/数与代数/整式的加减", "knowledge_gap", 3, "new",
              "去括号得 2a + 6b - a + b = a + 7b。"),
        _card("计算：(-12) + 5 - (-7) = ______。", "0", "数学/数与代数/有理数运算", "calculation", 2, "recovered",
              "-12 + 5 + 7 = 0。"),
    ],
    2: [  # 苏念慈
        _card("若 3x - 1 = 8，则 x = ______。", "3", "数学/数与代数/一元一次方程", "calculation", 2, "always_wrong",
              "3x = 9，x = 3。"),
        _card("数轴上点 A 表示 2，点 B 在点 A 左侧 6 个单位长度处，点 B 表示的数是 ______。", "-4",
              "数学/数与代数/绝对值与数轴", "misread", 2, "new", "左侧表示减小：2 - 6 = -4。"),
        _card("一个角的余角比它本身小 20°，这个角是 ______ 度。", "55", "数学/图形与几何/角的计算", "knowledge_gap", 4,
              "new", "设这个角为 x，则 90 - x = x - 20，解得 x = 55。"),
    ],
    3: [  # 陈一鸣
        _card("计算：(-5) × (-4) = ______。", "20", "数学/数与代数/有理数运算", "calculation", 1, "new",
              "负负得正，5 × 4 = 20。"),
    ],
    4: [  # 赵清和
        _card("解方程：x/2 + 1 = 4。", "x = 6", "数学/数与代数/一元一次方程", "calculation", 2, "new",
              "x/2 = 3，两边同乘 2 得 x = 6。"),
    ],
}


def seed_demo(conn, *, as_of: str = "2026-12-25", label_pack_path: str | Path | None = None) -> dict[str, Any]:
    """写入示例班级、学生、24 张错题卡片与对应复习历史（幂等）。"""
    existing = get_meta(conn, "demo_class_id")
    if existing:
        class_id = int(existing)
        return {
            "created": False,
            "class_id": class_id,
            "student_ids": [s.id for s in list_students(conn, class_id)],
            "cards_created": 0,
            "reviews_created": 0,
        }

    as_of_date = parse_iso_date(as_of, "as_of")
    created_cards: list[tuple[int, str]] = []  # (card_id, pattern)

    with conn:
        import_label_pack(conn, load_label_pack(label_pack_path))
        class_id = create_class(conn, DEMO_CLASS_NAME, DEMO_CLASS_GRADE)
        student_ids = [create_student(conn, class_id, name, f"{i + 1:02d}") for i, name in enumerate(DEMO_STUDENTS)]
        points = {p.path: p.id for p in list_knowledge_points(conn)}

        def create_from_spec(spec: dict[str, Any], student_id: int | None) -> None:
            point_id = points.get(spec["point"]) or ensure_point(conn, spec["point"])
            created_on = (as_of_date - timedelta(days=PATTERN_SPECS[spec["pattern"]]["created_days_ago"])).isoformat()
            card_id = create_card(
                conn,
                class_id=class_id,
                stem=spec["stem"],
                answer=spec["answer"],
                analysis=spec["analysis"],
                cause=spec["cause"],
                knowledge_point_ids=[point_id],
                difficulty=spec["difficulty"],
                student_id=student_id,
                created_on=created_on,
            )
            created_cards.append((card_id, spec["pattern"]))

        for spec in COMMON_CARD_SPECS:
            create_from_spec(spec, None)
        for student_index, specs in PERSONAL_CARD_SPECS.items():
            for spec in specs:
                create_from_spec(spec, student_ids[student_index])
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('demo_class_id', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(class_id),),
        )

    # 复习历史：按“到期才出现在周卷上”的规则生成事件，再按日期批量录入
    events_by_date: dict[str, list[tuple[int, str]]] = {}
    for card_id, pattern in created_cards:
        pattern_spec = PATTERN_SPECS[pattern]
        if not pattern_spec["weeks_ago"]:
            continue
        state = get_schedule(conn, card_id)
        for weeks_ago in sorted(pattern_spec["weeks_ago"], reverse=True):
            review_date = as_of_date - timedelta(days=7 * weeks_ago)
            review_iso = review_date.isoformat()
            if state.due_date > review_iso:
                continue  # 未到期，不出现在当周复习卷
            grade = pattern_spec["grade"]
            events_by_date.setdefault(review_iso, []).append((card_id, grade))
            state = apply_review(state, grade, review_date)

    reviews_created = 0
    for review_iso in sorted(events_by_date):
        outcomes = grade_batch(conn, events_by_date[review_iso], review_iso, track_batch=False)
        reviews_created += len(outcomes)

    return {
        "created": True,
        "class_id": class_id,
        "student_ids": student_ids,
        "cards_created": len(created_cards),
        "reviews_created": reviews_created,
    }


def _confirm_scan_draft(
    conn,
    draft_id: int,
    question: dict[str, Any],
    *,
    student_id: int | None,
    as_of: str,
) -> int:
    point_id = resolve_point(conn, question["knowledge_point"]).id
    return confirm_draft(
        conn,
        draft_id,
        stem=question["text"],
        answer=question["answer"],
        analysis="",
        cause=question["cause"],
        knowledge_point_ids=[point_id],
        difficulty=int(question["difficulty"]),
        student_id=student_id,
        reviewed_on=as_of,
    )


def run_demo(out_dir: str | Path, *, as_of: str = "2026-12-25") -> dict[str, Any]:
    """运行完整演示流程，并把全部产物写到 out_dir。

    安全约束：只清理“空目录”或带有 ``.wengu_demo_generated`` 标记的目录；
    若 out_dir 已存在且含其他文件，则拒绝执行并保留原有文件，防止误删教师资料。
    """
    out = Path(out_dir).expanduser().resolve()
    if out.exists() and not out.is_dir():
        raise ValueError(f"演示输出路径不是目录：{out}")
    marker = out / DEMO_MARKER_NAME
    if out.exists() and any(out.iterdir()) and not marker.exists():
        raise ValueError(
            f"演示输出目录已存在且不是本工具生成的目录：{out}。"
            "为避免覆盖或删除其中已有文件已停止；请更换 --out 目录，或确认后手动清空该目录再重试。"
        )
    out.mkdir(parents=True, exist_ok=True)
    marker.write_text("generated by wengu demo; re-running demo may clean papers/ and reports/ here\n", encoding="utf-8")

    demo_home = out / "wengu_demo_data"
    papers_dir = out / "papers"
    reports_dir = out / "reports"
    for generated_dir in (demo_home, papers_dir, reports_dir):
        if generated_dir.exists():
            if not generated_dir.is_dir():
                raise ValueError(f"演示输出目录中存在同名文件，无法清理：{generated_dir}")
            shutil.rmtree(generated_dir)

    settings = Settings.load(home=demo_home)
    settings.ensure_dirs()
    conn = connect(settings.db_path)
    init_db(conn)

    try:
        seeded = seed_demo(conn, as_of=as_of)
        class_id = int(seeded["class_id"])
        student_ids: list[int] = seeded["student_ids"]

        # 1) 扫描样本入库（sidecar 仅用于无 OCR 环境演示；真实使用请换 tesseract / paddleocr）
        scan_pages = sorted(SCANS_DIR.glob("*.png"))
        if not scan_pages:
            raise FileNotFoundError(
                f"语料库中没有扫描样本：{SCANS_DIR}。请先运行：python corpora/build_corpora.py"
            )
        batch_reports: dict[str, Any] = {}
        for page in scan_pages:
            report = intake_scan(
                conn,
                page,
                class_id=class_id,
                settings=settings,
                engine_name="sidecar",
                created_at=f"{as_of}T09:00:00+00:00",
            )
            batch_reports[page.stem] = report

        # 2) 模拟教师校对：确认 4 道，余下 12 道留给 Web 界面演示
        def expected_question(stem: str, region_index: int) -> dict[str, Any]:
            data = json.loads((SCANS_DIR / f"{stem}.expected.json").read_text(encoding="utf-8"))
            return data["expected_questions"][region_index]

        confirmed_records: list[dict[str, Any]] = []
        plan_to_confirm = [
            ("sample_math_01", 0, None),
            ("sample_math_01", 1, None),
            ("sample_chinese_01", 2, student_ids[0]),
            ("sample_english_01", 0, None),
        ]
        for stem, region_index, student_id in plan_to_confirm:
            report = batch_reports[stem]
            draft_id = report.draft_ids[region_index]
            question = expected_question(stem, region_index)
            card_id = _confirm_scan_draft(conn, draft_id, question, student_id=student_id, as_of=as_of)
            confirmed_records.append(
                {
                    "draft_id": draft_id,
                    "region_index": region_index,
                    "card_id": card_id,
                    "student_id": student_id,
                    "stem": question["text"],
                }
            )

        # 3) 周五组卷：共性卷 + 个人差异卷
        pack = generate_weekly_pack(
            conn,
            class_id=class_id,
            paper_date=as_of,
            out_dir=papers_dir,
            size=10,
            settings=settings,
        )

        # 4) 学情报告
        report_artifacts = generate_class_report(
            conn,
            class_id=class_id,
            out_dir=reports_dir,
            as_of=as_of,
            font_path=settings.font_path,
        )

        # 5) 语料指标与学期仿真
        metrics = evaluate_corpora(CORPORA_DIR, engine_name="sidecar")
        (out / "corpora_metrics.json").write_text(
            json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        simulation = run_semester_simulation()
        (out / "simulation_summary.json").write_text(
            json.dumps(simulation.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

        pending_drafts = conn.execute("SELECT COUNT(*) AS c FROM ocr_drafts WHERE status = 'pending'").fetchone()["c"]
        total_cards = conn.execute("SELECT COUNT(*) AS c FROM cards WHERE status = 'active'").fetchone()["c"]
        common_cards = conn.execute(
            "SELECT COUNT(*) AS c FROM cards WHERE status = 'active' AND student_id IS NULL"
        ).fetchone()["c"]
        personal_cards = int(total_cards) - int(common_cards)
        review_count = conn.execute("SELECT COUNT(*) AS c FROM reviews").fetchone()["c"]

        student_names = dict(zip(student_ids, DEMO_STUDENTS))
        summary: dict[str, Any] = {
            "generated_at": utc_now(),
            "as_of": as_of,
            "class_id": class_id,
            "class_name": DEMO_CLASS_NAME,
            "db_path": str(settings.db_path),
            "home": str(settings.home),
            "students": len(student_ids),
            "cards": {"total": int(total_cards), "common": int(common_cards), "personal": personal_cards},
            "seeded": seeded,
            "scan_batches": [
                {
                    "page": f"{stem}.png",
                    "batch_id": report.batch_id,
                    "engine": report.engine,
                    "segments": report.segment_count,
                    "skew_angle_deg": round(report.skew_angle, 3),
                    "draft_ids": list(report.draft_ids),
                }
                for stem, report in batch_reports.items()
            ],
            "confirmed_drafts": confirmed_records,
            "pending_drafts": int(pending_drafts),
            "reviews": int(review_count),
            "papers": [
                {
                    "id": paper.id,
                    "kind": paper.kind.value,
                    "student_id": paper.student_id,
                    "student_name": student_names.get(paper.student_id) if paper.student_id is not None else None,
                    "title": paper.title,
                    "question_count": paper.question_count,
                    "pdf_path": paper.pdf_path,
                }
                for paper in pack.papers
            ],
            "skipped_students": [item for item in pack.skipped if item["kind"] == "personal"],
            "report": {
                "pdf_path": str(report_artifacts.pdf_path),
                "md_path": str(report_artifacts.md_path),
                "page_count": report_artifacts.page_count,
                "summary_line": report_artifacts.report.summary_line,
            },
            "corpora_metrics": {
                "passed": metrics["passed"],
                "aggregate": metrics["aggregate"],
                "checks": metrics["checks"],
            },
            "simulation": {
                "digest": simulation.digest(),
                "checks": simulation.summary["checks"],
                "patterns": simulation.summary["patterns"],
            },
            "web_command": f'python -m wengu --home "{demo_home}" web --port 8765',
        }
        (out / "demo_summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (out / "DEMO_SUMMARY.md").write_text(_render_demo_summary(summary), encoding="utf-8")
        return summary
    finally:
        conn.close()


def _render_demo_summary(summary: dict[str, Any]) -> str:
    agg = summary["corpora_metrics"]["aggregate"]
    sim = summary["simulation"]
    lines: list[str] = []
    lines.append("# 温故 WenGu 端到端演示结果")
    lines.append("")
    lines.append(f"- 演示日期（组卷日）：{summary['as_of']}")
    lines.append(f"- 演示数据目录：`{summary['home']}`")
    lines.append(f"- 数据库：`{summary['db_path']}`")
    lines.append(f"- 示例班级：{summary['class_name']}（{summary['students']} 名化名学生，全部为化名）")
    lines.append("")
    lines.append("## 一、数据概况")
    lines.append("")
    lines.append(
        f"- 错题卡片共 **{summary['cards']['total']}** 张（班级共性 {summary['cards']['common']} / 个人 {summary['cards']['personal']}）"
    )
    lines.append(f"- 已录入复习结果 **{summary['reviews']}** 条")
    lines.append(f"- 扫描入库 **{len(summary['scan_batches'])}** 页，自动切出题块并生成待校对草稿")
    lines.append(
        f"- 已校对确认 **{len(summary['confirmed_drafts'])}** 条，仍有 **{summary['pending_drafts']}** 条待校对（留给 Web 界面演示）"
    )
    lines.append("")
    lines.append("### 扫描入库明细（sidecar 引擎仅用于演示切题与队列链路）")
    lines.append("")
    lines.append("| 页面 | 批次 | 切出题块 | 矫正角度 |")
    lines.append("|---|---:|---:|---:|")
    for batch in summary["scan_batches"]:
        lines.append(
            f"| {batch['page']} | #{batch['batch_id']} | {batch['segments']} | {batch['skew_angle_deg']:+.2f}° |"
        )
    lines.append("")
    lines.append("## 二、生成的复习卷")
    lines.append("")
    lines.append("| 类型 | 学生 | 题量 | 文件 |")
    lines.append("|---|---|---:|---|")
    for paper in summary["papers"]:
        kind_label = PaperKind(paper["kind"]).label
        student_label = "全班" if paper["student_id"] is None else paper.get("student_name") or f"学生 #{paper['student_id']}"
        lines.append(
            f"| {kind_label} | {student_label} | {paper['question_count']} | `{Path(paper['pdf_path']).name}` |"
        )
    lines.append("")
    skipped = summary["skipped_students"]
    if skipped:
        lines.append("未生成个人卷的学生：" + "、".join(f"{s['name']}（{s['reason']}）" for s in skipped))
        lines.append("")
    lines.append("## 三、学情报告")
    lines.append("")
    lines.append(f"- {summary['report']['summary_line']}")
    lines.append(
        f"- PDF：`{Path(summary['report']['pdf_path']).name}`（{summary['report']['page_count']} 页）；"
        f"Markdown：`{Path(summary['report']['md_path']).name}`"
    )
    lines.append("")
    lines.append("## 四、质量指标与调度仿真")
    lines.append("")
    lines.append(
        f"- 语料库切题：F1 = {agg['segment_f1']}，平均 IoU = {agg['mean_page_iou']}，"
        f"最大矫正误差 = {agg['skew_max_abs_error_deg']}°"
    )
    lines.append(
        f"- 字符准确率（sidecar 模拟初稿，非真实 OCR）：{agg['ocr_char_accuracy']}；"
        "真实 OCR 需安装 Tesseract / PaddleOCR 后重跑 `python -m wengu eval-corpora --engine tesseract`"
    )
    lines.append(
        f"- 学期仿真：事件摘要 `{sim['digest'][:16]}…`；间隔收紧检查={sim['checks']['tightening_ok']}，"
        f"已掌握题间隔下限检查={sim['checks']['mastered_interval_floor_ok']}，"
        f"已掌握题少安排={sim['checks']['mastered_under_scheduled']}"
    )
    lines.append("")
    lines.append("## 五、启动本地校对台（演示数据库）")
    lines.append("")
    lines.append("```bash")
    lines.append(summary["web_command"])
    lines.append("```")
    lines.append("")
    lines.append("浏览器打开后可在“待校对录入”中继续校对剩余草稿，在“批量录入对错”中提交复习结果。")
    lines.append("")
    return "\n".join(lines)
