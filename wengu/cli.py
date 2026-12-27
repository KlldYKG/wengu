"""温故 WenGu 统一命令行入口。

用法示例：
    python -m wengu init
    python -m wengu demo --out output/demo
    python -m wengu paper weekly --class-id 1 --date 2026-12-25
    python -m wengu --home output/demo/wengu_demo_data web --port 8765
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .cards import tags
from .cards.repository import (
    create_class,
    create_student,
    get_card,
    get_student,
    list_cards_with_schedule,
    list_classes,
    list_drafts,
    list_students,
    update_card,
)
from .cards.service import confirm_draft, reject_draft, undo_confirm_draft, undo_last_confirm
from .config import Settings
from .db import connect, init_db, today_iso
from .demo import CORPORA_DIR, run_demo, seed_demo
from .maintenance import backup_database, export_class_data, restore_database
from .models import GRADE_LABELS
from .pipeline.contracts import OCREngineUnavailable
from .pipeline.intake import intake_scan
from .pipeline.metrics import evaluate_corpora
from .print.service import generate_common_paper, generate_personal_paper, generate_weekly_pack
from .reports.knowledge import generate_class_report
from .scheduler.service import due_queue, grade_batch, undo_last_grade_batch
from .scheduler.simulation import run_semester_simulation


def _settings(args: argparse.Namespace) -> Settings:
    return Settings.load(home=args.home, db_path=args.db, font_path=args.font)


def _open(args: argparse.Namespace):
    settings = _settings(args)
    settings.ensure_dirs()
    conn = connect(settings.db_path)
    init_db(conn)
    return settings, conn


def _short(text: str, limit: int = 36) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _print_drafts(drafts) -> None:
    if not drafts:
        print("（没有符合条件的草稿）")
        return
    for draft in drafts:
        confidence = "—" if draft.ocr_confidence is None else f"{draft.ocr_confidence:.0%}"
        print(
            f"#{draft.id:>3} | 班级 {draft.class_id} | 批次 {draft.batch_id} | 第 {draft.region_index + 1} 块 | "
            f"引擎 {draft.engine} | 置信度 {confidence} | {_short(draft.ocr_text, 30)}"
        )


# ---------------------------------------------------------------------------
# 子命令实现
# ---------------------------------------------------------------------------
def cmd_init(args: argparse.Namespace) -> int:
    settings, conn = _open(args)
    try:
        pack = tags.load_label_pack(args.label_pack) if args.label_pack else tags.load_label_pack()
        with conn:
            created_points = tags.import_label_pack(conn, pack)
        print(f"数据库已初始化：{settings.db_path}")
        print(f"数据目录：{settings.home}")
        print(f"标签包：{pack.get('name', '未命名')}（本次新增 {created_points} 个知识点）")
        if args.demo:
            info = seed_demo(conn, as_of=args.date, label_pack_path=args.label_pack)
            if info["created"]:
                print(
                    f"示例数据已写入：班级 #{info['class_id']}，学生 {len(info['student_ids'])} 名，"
                    f"错题卡片 {info['cards_created']} 张，复习记录 {info['reviews_created']} 条"
                )
            else:
                print(f"示例数据已存在（班级 #{info['class_id']}），未重复写入。")
        print("下一步：运行 `python -m wengu demo` 查看端到端演示，或 `python -m wengu web` 打开校对台。")
    finally:
        conn.close()
    return 0


def cmd_seed_demo(args: argparse.Namespace) -> int:
    settings, conn = _open(args)
    try:
        info = seed_demo(conn, as_of=args.date, label_pack_path=args.label_pack)
        if info["created"]:
            print(
                f"示例数据已写入：班级 #{info['class_id']}，学生 {len(info['student_ids'])} 名，"
                f"错题卡片 {info['cards_created']} 张，复习记录 {info['reviews_created']} 条"
            )
        else:
            print(f"示例数据已存在（班级 #{info['class_id']}），未重复写入。")
        print(f"数据库：{settings.db_path}")
    finally:
        conn.close()
    return 0


def cmd_class_list(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    try:
        classes = list_classes(conn)
        if not classes:
            print("（暂无班级，请先用 `python -m wengu class create --name 班级名` 创建）")
            return 0
        for classroom in classes:
            student_count = len(list_students(conn, classroom.id))
            print(f"#{classroom.id} | {classroom.name} | 年级：{classroom.grade or '—'} | 学生 {student_count} 名")
    finally:
        conn.close()
    return 0


def cmd_class_create(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    try:
        with conn:
            class_id = create_class(conn, args.name, args.grade or "")
        print(f"班级已创建：#{class_id} {args.name.strip()}")
    finally:
        conn.close()
    return 0


def cmd_student_list(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    try:
        students = list_students(conn, args.class_id)
        if not students:
            print("（该班级还没有学生）")
            return 0
        for student in students:
            print(f"#{student.id} | 学号 {student.student_no} | {student.name}")
    finally:
        conn.close()
    return 0


def cmd_student_add(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    try:
        with conn:
            student_id = create_student(conn, args.class_id, args.name, args.no or "")
        student = get_student(conn, student_id)
        print(f"学生已添加：#{student.id} {student.name}（学号 {student.student_no}，班级 #{student.class_id}）")
    finally:
        conn.close()
    return 0


def cmd_intake(args: argparse.Namespace) -> int:
    from .pipeline.ocr import engine_help

    settings, conn = _open(args)
    try:
        reports = []
        for image in args.images:
            report = intake_scan(
                conn,
                image,
                class_id=args.class_id,
                settings=settings,
                engine_name=args.ocr,
                do_deskew=not args.no_deskew,
                force=args.force,
            )
            reports.append(report)
            state = "已存在，跳过重复处理" if report.skipped_existing else "已入队"
            print(
                f"{Path(image).name}: {state}；批次 #{report.batch_id}，切出 {report.segment_count} 块，"
                f"矫正角 {report.skew_angle:+.2f}°，草稿 {len(report.draft_ids)} 条（引擎 {report.engine}）"
            )
        if reports and not args.no_open:
            print("下一步：运行 `python -m wengu drafts list` 查看，或 `python -m wengu web` 打开校对界面。")
    except OCREngineUnavailable as exc:
        print(f"OCR 引擎不可用：{exc}", file=sys.stderr)
        print("可用引擎：\n" + engine_help(), file=sys.stderr)
        print(
            "提示：若只想先体验完整链路，可使用 `--ocr sidecar`（需同名 .ocr.json 初稿，仅用于演示/测试，不是真实 OCR）。",
            file=sys.stderr,
        )
        return 2
    finally:
        conn.close()
    return 0


def cmd_drafts_list(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    try:
        drafts = list_drafts(conn, status=args.status, class_id=args.class_id)
        print(f"状态={args.status} 的草稿共 {len(drafts)} 条：")
        _print_drafts(drafts)
    finally:
        conn.close()
    return 0


def cmd_drafts_confirm(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    try:
        point_ids = []
        if args.point:
            for reference in args.point:
                point_ids.append(tags.resolve_point(conn, reference).id)
        card_id = confirm_draft(
            conn,
            args.draft_id,
            stem=args.stem,
            answer=args.answer,
            analysis=args.analysis or "",
            cause=args.cause,
            knowledge_point_ids=point_ids,
            difficulty=args.difficulty,
            student_id=args.student,
            reviewed_on=args.date,
        )
        print(f"草稿 #{args.draft_id} 已确认入库为错题卡片 #{card_id}。")
    finally:
        conn.close()
    return 0


def cmd_drafts_reject(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    try:
        reject_draft(conn, args.draft_id)
        print(f"草稿 #{args.draft_id} 已标记为忽略。")
    finally:
        conn.close()
    return 0


def cmd_drafts_undo(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    try:
        if args.draft_id is not None:
            card_id = undo_confirm_draft(conn, args.draft_id)
            print(f"已撤销草稿 #{args.draft_id} 的确认：草稿恢复为待校对，卡片 #{card_id} 已删除。")
        else:
            draft_id, card_id = undo_last_confirm(conn, class_id=args.class_id)
            print(f"已撤销最近一次确认：草稿 #{draft_id} 恢复为待校对，卡片 #{card_id} 已删除。")
    finally:
        conn.close()
    return 0


def cmd_cards_list(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    try:
        cards = list_cards_with_schedule(
            conn,
            class_id=args.class_id,
            scope=args.scope,
            student_id=args.student_id,
            status="active",
        )
        if args.json:
            print(json.dumps(cards, ensure_ascii=False, indent=2))
            return 0
        print(f"符合条件的错题卡片共 {len(cards)} 张：")
        for card in cards:
            owner = "班级共性" if card["student_id"] is None else f"学生 #{card['student_id']}"
            mastered = "已掌握" if card["mastered"] else f"掌握度 {card['mastery']}"
            print(
                f"#{card['id']:>3} | {owner} | {card['cause_label']} | {mastered} | "
                f"下次 {card['due_date']} | {_short(card['stem'], 34)}"
            )
    finally:
        conn.close()
    return 0


def cmd_cards_edit(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    try:
        changes: dict[str, object] = {}
        if args.stem is not None:
            changes["stem"] = args.stem
        if args.answer is not None:
            changes["answer"] = args.answer
        if args.analysis is not None:
            changes["analysis"] = args.analysis
        if args.cause is not None:
            changes["cause"] = args.cause
        if args.difficulty is not None:
            changes["difficulty"] = args.difficulty
        if args.point and args.clear_points:
            raise ValueError("--point 与 --clear-points 不能同时使用")
        if args.clear_points:
            changes["knowledge_point_ids"] = []
        elif args.point:
            changes["knowledge_point_ids"] = [
                tags.resolve_point(conn, reference).id for reference in args.point
            ]
        if args.common:
            changes["student_id"] = None
        elif args.student is not None:
            changes["student_id"] = args.student
        if not changes:
            raise ValueError(
                "至少指定一个要修改的字段（--stem / --answer / --analysis / --cause / --difficulty / "
                "--point / --clear-points / --student / --common）"
            )
        with conn:
            update_card(conn, args.card_id, **changes)
        card = get_card(conn, args.card_id)
        owner = "班级共性" if card.student_id is None else f"学生 #{card.student_id}"
        point_text = card.primary_point.path if card.primary_point else "未标注知识点"
        print(
            f"卡片 #{card.id} 已更新：归属={owner} · 错因={card.cause.label} · 难度={card.difficulty} · "
            f"知识点={point_text} · 题干={_short(card.stem, 30)}"
        )
    finally:
        conn.close()
    return 0


def cmd_backup(args: argparse.Namespace) -> int:
    settings = _settings(args)
    report = backup_database(settings, out_dir=args.out, name=args.name)
    counts = report["counts"]
    print(f"备份完成：{report['path']}（{report['size_bytes']} 字节，完整性校验 {report['integrity']}）")
    print(
        f"  记录数：班级 {counts['classes']} · 学生 {counts['students']} · "
        f"错题卡片 {counts['cards']} · 复习记录 {counts['reviews']}"
    )
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    settings = _settings(args)
    report = restore_database(settings, args.backup_file, force=args.force)
    counts = report["counts"]
    print(f"恢复完成：{report['path']}（完整性校验 {report['integrity']}）")
    if report.get("safety_backup"):
        print(f"  覆盖前已自动备份原数据库：{report['safety_backup']}")
    print(
        f"  记录数：班级 {counts['classes']} · 学生 {counts['students']} · "
        f"错题卡片 {counts['cards']} · 复习记录 {counts['reviews']}"
    )
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    settings, conn = _open(args)
    try:
        out_dir = args.out or (settings.home / "exports")
        report = export_class_data(conn, args.class_id, out_dir=out_dir, fmt=args.format)
        counts = report["counts"]
        print(
            f"导出完成（{report['format'].upper()}）：学生 {counts['students']} 名 · "
            f"错题卡片 {counts['cards']} 张 · 复习记录 {counts['reviews']} 条"
        )
        for file_path in report["files"]:
            print(f"  已写入：{file_path}")
    finally:
        conn.close()
    return 0


def cmd_grade(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    try:
        if args.undo_last:
            result = undo_last_grade_batch(conn)
            card_list = "、".join(f"#{card_id}" for card_id in result.card_ids)
            print(
                f"已撤销最近一次批量录入（批次 #{result.batch_id}，复习日期 {result.reviewed_on}，"
                f"共 {result.restored_count} 张卡）：卡片 {card_list} 的调度状态已恢复，该批复习记录已删除。"
            )
            return 0
        entries: list[tuple[int, str]] = []
        for raw in (args.set or "").split(","):
            item = raw.strip()
            if not item:
                continue
            if "=" not in item:
                raise ValueError(f"--set 格式应为 '卡片ID=correct|incorrect'，收到 {item!r}")
            card_id_text, grade = item.split("=", 1)
            try:
                card_id = int(card_id_text.strip().lstrip("#"))
            except ValueError as exc:
                raise ValueError(f"卡片 id 非法：{card_id_text!r}") from exc
            entries.append((card_id, grade.strip()))
        outcomes = grade_batch(conn, entries, args.date, paper_id=args.paper_id)
        correct = sum(1 for o in outcomes if o.grade.value == "correct")
        print(f"已录入 {len(outcomes)} 条结果（答对 {correct} / 答错 {len(outcomes) - correct}）：")
        for o in outcomes:
            print(
                f"  卡片 #{o.card_id}: {GRADE_LABELS[o.grade.value]} → 下次复习 {o.due_after}"
                f"（间隔 {o.interval_after} 天，EF {o.ef_after:.2f}，掌握度 {o.mastery_after}）"
            )
    finally:
        conn.close()
    return 0


def cmd_queue(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    try:
        if args.common:
            scope, student_id = "common", None
        else:
            scope, student_id = None, args.student_id
        items = due_queue(conn, class_id=args.class_id, as_of=args.date, scope=scope, student_id=student_id)
        print(f"{args.date} 到期队列共 {len(items)} 题（按优先级排序；已掌握卡排最后）：")
        for item in items:
            mastered = "已掌握" if item.state.mastered else f"掌握度 {item.card.mastery}"
            print(
                f"  卡片 #{item.card.id:>3} | 到期 {item.state.due_date}（逾期 {item.overdue_days} 天） | "
                f"优先级 {item.priority:.2f} | {item.card.cause.label} | {mastered} | {_short(item.card.stem, 28)}"
            )
    finally:
        conn.close()
    return 0


def cmd_paper_common(args: argparse.Namespace) -> int:
    settings, conn = _open(args)
    try:
        out_dir = Path(args.out) if args.out else settings.papers_dir
        record = generate_common_paper(
            conn,
            class_id=args.class_id,
            paper_date=args.date,
            out_dir=out_dir,
            size=args.size,
            settings=settings,
        )
        print(f"共性错题卷已生成（试卷记录 #{record.id}，共 {record.question_count} 题）：{record.pdf_path}")
    finally:
        conn.close()
    return 0


def cmd_paper_personal(args: argparse.Namespace) -> int:
    settings, conn = _open(args)
    try:
        out_dir = Path(args.out) if args.out else settings.papers_dir
        record = generate_personal_paper(
            conn,
            class_id=args.class_id,
            student_id=args.student_id,
            paper_date=args.date,
            out_dir=out_dir,
            size=args.size,
            settings=settings,
        )
        print(f"个人差异卷已生成（试卷记录 #{record.id}，共 {record.question_count} 题）：{record.pdf_path}")
    finally:
        conn.close()
    return 0


def cmd_paper_weekly(args: argparse.Namespace) -> int:
    settings, conn = _open(args)
    try:
        out_dir = Path(args.out) if args.out else settings.papers_dir
        pack = generate_weekly_pack(
            conn,
            class_id=args.class_id,
            paper_date=args.date,
            out_dir=out_dir,
            size=args.size,
            settings=settings,
        )
        print(f"本周共生成 {len(pack.papers)} 份复习卷：")
        for record in pack.papers:
            print(f"  - {record.title}（{record.question_count} 题，记录 #{record.id}）：{record.pdf_path}")
        skipped_personal = [item for item in pack.skipped if item["kind"] == "personal"]
        if skipped_personal:
            print("未生成个人卷的学生：" + "、".join(f"{item['name']}（{item['reason']}）" for item in skipped_personal))
    finally:
        conn.close()
    return 0


def cmd_report_class(args: argparse.Namespace) -> int:
    settings, conn = _open(args)
    try:
        out_dir = Path(args.out) if args.out else settings.reports_dir
        artifacts = generate_class_report(
            conn,
            class_id=args.class_id,
            out_dir=out_dir,
            as_of=args.date,
            start=args.start,
            font_path=settings.font_path,
        )
        print(artifacts.report.summary_line)
        print(f"学情报告 PDF（{artifacts.page_count} 页）：{artifacts.pdf_path}")
        print(f"学情报告 Markdown：{artifacts.md_path}")
        for tip in artifacts.report.tips:
            print(f"  · {tip}")
    finally:
        conn.close()
    return 0


def cmd_eval_corpora(args: argparse.Namespace) -> int:
    from .pipeline.ocr import engine_help

    corpora_dir = Path(args.corpora) if args.corpora else CORPORA_DIR
    try:
        metrics = evaluate_corpora(corpora_dir, engine_name=args.ocr)
    except OCREngineUnavailable as exc:
        print(f"OCR 引擎不可用：{exc}", file=sys.stderr)
        print("可用引擎：\n" + engine_help(), file=sys.stderr)
        return 2
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    agg = metrics["aggregate"]
    print(f"语料库评估（引擎 {metrics['engine']}，{agg['pages']} 页 / {agg['expected_regions']} 个标注题块）：")
    print(
        f"  切题：命中 {agg['matched_regions']}，P={agg['segment_precision']}，R={agg['segment_recall']}，"
        f"F1={agg['segment_f1']}，平均 IoU={agg['mean_page_iou']}"
    )
    print(f"  倾斜矫正最大误差：{agg['skew_max_abs_error_deg']}°")
    if metrics["ocr_available"]:
        print(f"  OCR 字符准确率（{metrics['engine']}）：{agg['ocr_char_accuracy']}，CER={agg['ocr_cer']}")
    else:
        print(f"  OCR 未执行：{metrics['ocr_error']}")
    print(f"  检查结果：{metrics['checks']} → {'通过' if metrics['passed'] else '未通过'}")
    if args.out:
        print(f"  报告已写入：{Path(args.out)}")
    if not metrics["passed"]:
        if not metrics["ocr_available"]:
            print("提示：真实 OCR 需安装 Tesseract 或 PaddleOCR；无 OCR 环境可用 --ocr sidecar 验证切题与链路。", file=sys.stderr)
        return 1
    return 0


def cmd_simulate(args: argparse.Namespace) -> int:
    result = run_semester_simulation(weeks=args.weeks)
    payload = result.to_dict()
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"学期仿真：{result.weeks} 周 × 每模式 {result.cards_per_pattern} 张卡，共 {len(result.events)} 次复习事件")
    print(f"事件摘要（可复现性指纹）：{result.digest()}")
    for pattern, stats in result.summary["patterns"].items():
        print(
            f"  {pattern:<13} 每题复习 {stats['avg_reviews_per_card']:>5} 次 | 已掌握 {stats['mastered_cards']:>2} 张 | "
            f"期末平均间隔 {stats['avg_final_interval_days']:>5} 天 | 最低 EF {stats['min_final_ef']}"
        )
    checks = result.summary["checks"]
    print(f"检查结果：{checks}")
    if args.out:
        print(f"结果已写入：{Path(args.out)}")
    return 0 if all(value for key, value in checks.items() if isinstance(value, bool)) else 1


def cmd_web(args: argparse.Namespace) -> int:
    from .web.server import serve

    settings = _settings(args)
    serve(settings, host=args.host, port=args.port, open_browser=not args.no_browser)
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    out_dir = Path(args.out).expanduser().resolve() if args.out else (Path.cwd() / "output" / "demo")
    summary = run_demo(out_dir, as_of=args.date)
    print("温故 WenGu 演示流程已完成（扫描 → 校对 → 组卷 → 报告）：")
    print(f"  产物目录：{out_dir}")
    print(f"  演示数据库：{summary['db_path']}")
    print(
        f"  错题卡片 {summary['cards']['total']} 张（共性 {summary['cards']['common']} / 个人 {summary['cards']['personal']}），"
        f"复习记录 {summary['reviews']} 条，待校对草稿 {summary['pending_drafts']} 条"
    )
    print(f"  已生成复习卷 {len(summary['papers'])} 份（见 {out_dir / 'papers'}）")
    print(f"  学情报告（{summary['report']['page_count']} 页）：{summary['report']['pdf_path']}")
    print(f"  汇总说明：{out_dir / 'DEMO_SUMMARY.md'}")
    print(f"  语料库指标：通过={summary['corpora_metrics']['passed']}；学期仿真检查：{summary['simulation']['checks']}")
    print("打开本地校对台（演示数据库）：")
    print(f"  {summary['web_command']}")
    return 0


# ---------------------------------------------------------------------------
# 参数解析
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wengu",
        description="温故 WenGu — 本地优先的错题循环复习与纸质组卷工具（数据只保存在本机）",
    )
    parser.add_argument("--home", help="数据目录（默认 ./wengu_data 或环境变量 WENGU_HOME）")
    parser.add_argument("--db", help="SQLite 数据库文件路径（默认 <home>/wengu.db）")
    parser.add_argument("--font", help="中文字体文件路径（默认自动探测系统字体）")
    parser.add_argument("-V", "--version", action="version", version=f"wengu {__version__}")

    sub = parser.add_subparsers(dest="command", metavar="<命令>")

    p_init = sub.add_parser("init", help="初始化数据库与示例知识点标签包")
    p_init.add_argument("--demo", action="store_true", help="同时写入示例班级与错题数据")
    p_init.add_argument("--date", default="2026-12-25", help="示例数据的组卷基准日（默认 2026-12-25）")
    p_init.add_argument("--label-pack", help="自定义标签包 JSON 路径")
    p_init.set_defaults(func=cmd_init)

    p_seed = sub.add_parser("seed-demo", help="写入示例班级、错题与复习历史")
    p_seed.add_argument("--date", default="2026-12-25", help="示例数据的组卷基准日（默认 2026-12-25）")
    p_seed.add_argument("--label-pack", help="自定义标签包 JSON 路径")
    p_seed.set_defaults(func=cmd_seed_demo)

    p_class = sub.add_parser("class", help="班级管理")
    class_sub = p_class.add_subparsers(dest="class_command", metavar="<操作>")
    p_class_list = class_sub.add_parser("list", help="列出班级")
    p_class_list.set_defaults(func=cmd_class_list)
    p_class_create = class_sub.add_parser("create", help="新建班级")
    p_class_create.add_argument("--name", required=True, help="班级名称，如 七年级(3)班")
    p_class_create.add_argument("--grade", default="", help="年级（可选），如 七年级")
    p_class_create.set_defaults(func=cmd_class_create)

    p_student = sub.add_parser("student", help="学生管理")
    student_sub = p_student.add_subparsers(dest="student_command", metavar="<操作>")
    p_student_list = student_sub.add_parser("list", help="列出班级学生")
    p_student_list.add_argument("--class-id", type=int, required=True)
    p_student_list.set_defaults(func=cmd_student_list)
    p_student_add = student_sub.add_parser("add", help="向班级添加学生")
    p_student_add.add_argument("--class-id", type=int, required=True)
    p_student_add.add_argument("--name", required=True, help="学生姓名（示例建议使用化名）")
    p_student_add.add_argument("--no", help="学号（可选；不填则按班内顺序自动编号）")
    p_student_add.set_defaults(func=cmd_student_add)

    p_intake = sub.add_parser("intake", help="扫描页 → 矫正/切题/OCR 初稿 → 校对队列")
    p_intake.add_argument("images", nargs="+", help="一张或多张扫描/拍照图片")
    p_intake.add_argument("--class-id", type=int, required=True, help="所属班级 id")
    p_intake.add_argument(
        "--ocr",
        default="tesseract",
        help="OCR 引擎：tesseract（默认，真实 OCR）| paddleocr | sidecar（仅演示/测试）",
    )
    p_intake.add_argument("--no-deskew", action="store_true", help="关闭倾斜矫正")
    p_intake.add_argument("--force", action="store_true", help="同一图片重复处理，覆盖旧的未合并批次")
    p_intake.add_argument("--no-open", action="store_true", help="不打印下一步提示")
    p_intake.set_defaults(func=cmd_intake)

    p_drafts = sub.add_parser("drafts", help="校对队列管理")
    drafts_sub = p_drafts.add_subparsers(dest="drafts_command", metavar="<操作>")
    p_dl = drafts_sub.add_parser("list", help="列出草稿")
    p_dl.add_argument("--status", default="pending", choices=["pending", "confirmed", "rejected"])
    p_dl.add_argument("--class-id", type=int)
    p_dl.set_defaults(func=cmd_drafts_list)

    p_dc = drafts_sub.add_parser("confirm", help="确认一条草稿并创建错题卡片")
    p_dc.add_argument("draft_id", type=int)
    p_dc.add_argument("--stem", required=True, help="校对后的题干")
    p_dc.add_argument("--answer", required=True, help="答案（印在答案页）")
    p_dc.add_argument("--cause", required=True, help="错因：knowledge_gap / misread / calculation / expression")
    p_dc.add_argument("--point", action="append", default=[], help="知识点路径或 id，可重复指定（第一个为主知识点）")
    p_dc.add_argument("--student", type=int, help="归属学生 id；不填则为班级共性错题")
    p_dc.add_argument("--difficulty", type=int, default=3, help="难度 1~5（默认 3）")
    p_dc.add_argument("--analysis", help="解析（可选）")
    p_dc.add_argument("--date", help="录入日期 YYYY-MM-DD（默认今天）")
    p_dc.set_defaults(func=cmd_drafts_confirm)

    p_dr = drafts_sub.add_parser("reject", help="忽略一条草稿")
    p_dr.add_argument("draft_id", type=int)
    p_dr.set_defaults(func=cmd_drafts_reject)

    p_du = drafts_sub.add_parser("undo", help="撤销已确认草稿（恢复待校对并删除刚创建的卡片）")
    p_du.add_argument("draft_id", nargs="?", type=int, help="草稿 id；不填则撤销最近一次确认")
    p_du.add_argument("--class-id", type=int, help="未指定草稿 id 时，只在该班级内查找最近一次确认")
    p_du.set_defaults(func=cmd_drafts_undo)

    p_cards = sub.add_parser("cards", help="错题卡片管理")
    cards_sub = p_cards.add_subparsers(dest="cards_command", metavar="<操作>")
    p_cl = cards_sub.add_parser("list", help="列出卡片与调度摘要")
    p_cl.add_argument("--class-id", type=int)
    p_cl.add_argument("--scope", choices=["common", "personal"])
    p_cl.add_argument("--student-id", type=int)
    p_cl.add_argument("--json", action="store_true", help="输出 JSON")
    p_cl.set_defaults(func=cmd_cards_list)

    p_ce = cards_sub.add_parser("edit", help="修改已入库卡片的题干、答案、错因、难度、知识点或归属")
    p_ce.add_argument("--id", dest="card_id", type=int, required=True, help="卡片 id")
    p_ce.add_argument("--stem", help="新题干")
    p_ce.add_argument("--answer", help="新答案")
    p_ce.add_argument("--analysis", help="新解析（传空字符串可清空）")
    p_ce.add_argument("--cause", help="新错因：knowledge_gap / misread / calculation / expression")
    p_ce.add_argument("--difficulty", type=int, help="新难度 1~5")
    p_ce.add_argument("--point", action="append", help="替换知识点（路径或 id，可重复指定，第一个为主知识点）")
    p_ce.add_argument("--clear-points", action="store_true", help="清空知识点标注")
    edit_scope = p_ce.add_mutually_exclusive_group()
    edit_scope.add_argument("--common", action="store_true", help="改为班级共性错题")
    edit_scope.add_argument("--student", type=int, help="改为某学生的个人错题（学生 id）")
    p_ce.set_defaults(func=cmd_cards_edit)

    p_grade = sub.add_parser("grade", help="批量录入复习结果（对/错），或撤销最近一次批量录入")
    grade_action = p_grade.add_mutually_exclusive_group(required=True)
    grade_action.add_argument("--set", help='形如 "1=correct,2=incorrect" 或 "1=对,2=错"')
    grade_action.add_argument("--undo-last", action="store_true", help="撤销最近一次批量录入（恢复调度状态并删除该批复习记录）")
    p_grade.add_argument("--date", default=today_iso(), help="复习日期 YYYY-MM-DD（默认今天）")
    p_grade.add_argument("--paper-id", type=int, help="关联的试卷记录 id（可选）")
    p_grade.set_defaults(func=cmd_grade)

    p_queue = sub.add_parser("queue", help="查看到期队列")
    p_queue.add_argument("--class-id", type=int, required=True)
    p_queue.add_argument("--date", default=today_iso(), help="查看日期 YYYY-MM-DD（默认今天）")
    p_queue.add_argument("--common", action="store_true", help="只看班级共性错题")
    p_queue.add_argument("--student-id", type=int, help="只看某个学生的个人错题")
    p_queue.set_defaults(func=cmd_queue)

    p_paper = sub.add_parser("paper", help="组卷并打印 PDF")
    paper_sub = p_paper.add_subparsers(dest="paper_command", metavar="<类型>")
    for name, help_text, extra in (
        ("common", "生成班级共性错题卷", "common"),
        ("personal", "生成某学生个人差异卷", "personal"),
        ("weekly", "一键生成本周全部复习卷（共性 + 个人）", "weekly"),
    ):
        p = paper_sub.add_parser(name, help=help_text)
        p.add_argument("--class-id", type=int, required=True)
        p.add_argument("--date", default=today_iso(), help="组卷日期 YYYY-MM-DD（默认今天）")
        p.add_argument("--size", type=int, default=12, help="目标题量（默认 12；到期不足时按实际题量出卷）")
        p.add_argument("--out", help="PDF 输出目录（默认 <home>/papers）")
        if extra == "personal":
            p.add_argument("--student-id", type=int, required=True)
            p.set_defaults(func=cmd_paper_personal)
        elif extra == "common":
            p.set_defaults(func=cmd_paper_common)
        else:
            p.set_defaults(func=cmd_paper_weekly)

    p_report = sub.add_parser("report", help="学情报告")
    report_sub = p_report.add_subparsers(dest="report_command", metavar="<类型>")
    p_rc = report_sub.add_parser("class", help="生成班级学情报告（按知识点，无学生排名）")
    p_rc.add_argument("--class-id", type=int, required=True)
    p_rc.add_argument("--date", default=today_iso(), help="统计截止日期 YYYY-MM-DD（默认今天）")
    p_rc.add_argument("--start", help="复习记录统计起始日期（可选）")
    p_rc.add_argument("--out", help="输出目录（默认 <home>/reports）")
    p_rc.set_defaults(func=cmd_report_class)

    p_backup = sub.add_parser("backup", help="备份当前数据库（一致性快照 + 完整性校验）")
    p_backup.add_argument("--out", help="备份输出目录（默认 <home>/backups）")
    p_backup.add_argument("--name", help="备份文件名（默认 wengu_backup_<时间戳>.db；不能包含路径）")
    p_backup.set_defaults(func=cmd_backup)

    p_restore = sub.add_parser("restore", help="从备份文件恢复数据库（覆盖前自动备份当前数据库）")
    p_restore.add_argument("backup_file", help="备份文件路径")
    p_restore.add_argument("--force", action="store_true", help="目标数据库已存在时允许覆盖")
    p_restore.set_defaults(func=cmd_restore)

    p_export = sub.add_parser("export", help="导出班级错题数据（JSON 或 CSV）")
    p_export.add_argument("--class-id", type=int, required=True)
    p_export.add_argument(
        "--format", choices=["json", "csv"], default="csv", help="导出格式（默认 csv，Excel 可直接打开）"
    )
    p_export.add_argument("--out", help="输出目录（默认 <home>/exports）")
    p_export.set_defaults(func=cmd_export)

    p_eval = sub.add_parser("eval-corpora", help="运行语料库切题/OCR 指标评估")
    p_eval.add_argument("--corpora", help="语料库目录（默认项目 corpora/）")
    p_eval.add_argument("--ocr", default="sidecar", help="OCR 引擎（默认 sidecar；真实 OCR 用 tesseract / paddleocr）")
    p_eval.add_argument("--out", help="指标 JSON 输出路径")
    p_eval.set_defaults(func=cmd_eval_corpora)

    p_sim = sub.add_parser("simulate", help="运行一学期调度仿真并验证调度性质")
    p_sim.add_argument("--weeks", type=int, default=16, help="仿真周数（默认 16）")
    p_sim.add_argument("--out", help="结果 JSON 输出路径")
    p_sim.set_defaults(func=cmd_simulate)

    p_web = sub.add_parser("web", help="启动本地校对 Web 界面（默认 http://127.0.0.1:8765）")
    p_web.add_argument("--port", type=int, default=8765)
    p_web.add_argument("--host", default="127.0.0.1")
    p_web.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    p_web.set_defaults(func=cmd_web)

    p_demo = sub.add_parser("demo", help="一键运行端到端演示并生成全部产物")
    p_demo.add_argument(
        "--out",
        help="演示产物输出目录（默认 ./output/demo；须为空目录或由本命令先前生成的目录，否则拒绝覆盖）",
    )
    p_demo.add_argument("--date", default="2026-12-25", help="组卷基准日（默认 2026-12-25）")
    p_demo.set_defaults(func=cmd_demo)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    if getattr(args, "func", None) is None:
        parser.print_help()
        return 0
    try:
        return int(args.func(args) or 0)
    except OCREngineUnavailable as exc:
        print(f"OCR 引擎不可用：{exc}", file=sys.stderr)
        return 2
    except (ValueError, FileNotFoundError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
