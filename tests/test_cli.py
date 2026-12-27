"""命令行入口测试：直接调用 main() 验证各子命令与退出码，并做一次真实子进程冒烟。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from wengu import __version__
from wengu.cli import main


def _run(capsys, argv: list[str]) -> tuple[int, str, str]:
    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_version_and_help(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(["--version"])
    assert exc_info.value.code == 0
    assert f"wengu {__version__}" in capsys.readouterr().out
    code, out, err = _run(capsys, [])
    assert code == 0 and "温故 WenGu" in out and err == ""


def test_init_seed_and_readonly_commands(tmp_path: Path, capsys):
    home = tmp_path / "home"
    code, out, err = _run(capsys, ["--home", str(home), "init"])
    assert code == 0 and "数据库已初始化" in out and "本次新增 25 个知识点" in out
    assert (home / "wengu.db").exists() and (home / "crops").is_dir()
    code, out, _ = _run(capsys, ["--home", str(home), "init"])
    assert code == 0 and "本次新增 0 个知识点" in out

    code, out, err = _run(capsys, ["--home", str(home), "seed-demo", "--date", "2026-12-25"])
    assert code == 0 and "错题卡片 24 张" in out and "复习记录 48 条" in out and err == ""
    code, out, _ = _run(capsys, ["--home", str(home), "seed-demo", "--date", "2026-12-25"])
    assert code == 0 and "示例数据已存在" in out

    code, out, _ = _run(capsys, ["--home", str(home), "queue", "--class-id", "1", "--date", "2026-12-25"])
    assert code == 0 and "到期队列共 21 题" in out
    queue_items_output = out.split("\n", 1)[1]
    assert "已掌握" not in queue_items_output  # 队列里没有已掌握卡（说明行除外）
    code, out, _ = _run(capsys, ["--home", str(home), "queue", "--class-id", "1", "--date", "2026-12-25", "--common"])
    assert code == 0 and "到期队列共 9 题" in out
    code, out, _ = _run(capsys, ["--home", str(home), "cards", "list", "--class-id", "1"])
    assert code == 0 and "符合条件的错题卡片共 24 张" in out
    code, out, _ = _run(capsys, ["--home", str(home), "cards", "list", "--class-id", "1", "--json"])
    assert code == 0
    cards = json.loads(out)
    assert len(cards) == 24 and {"id", "due_date", "mastery", "cause_label", "ease_factor"} <= set(cards[0])

    # 参数非法时返回 2 并输出中文错误
    code, out, err = _run(capsys, ["--home", str(home), "queue", "--class-id", "999", "--date", "2026-12-25"])
    assert code == 2 and "班级不存在" in err
    code, out, err = _run(capsys, ["--home", str(home), "grade", "--set", "1=maybe", "--date", "2026-12-25"])
    assert code == 2 and "未知结果" in err
    code, out, err = _run(capsys, ["--home", str(home), "paper", "weekly", "--class-id", "999", "--date", "2026-12-25"])
    assert code == 2 and "班级不存在" in err
    code, out, err = _run(capsys, ["--home", str(home), "report", "class", "--class-id", "1", "--date", "2026/12/25"])
    assert code == 2 and "YYYY-MM-DD" in err


def test_class_and_student_roster_commands(tmp_path: Path, capsys):
    home = tmp_path / "home"
    assert main(["--home", str(home), "init"]) == 0
    capsys.readouterr()
    code, out, _ = _run(capsys, ["--home", str(home), "class", "list"])
    assert code == 0 and "暂无班级" in out
    code, out, _ = _run(capsys, ["--home", str(home), "class", "create", "--name", "八年级(2)班", "--grade", "八年级"])
    assert code == 0 and "班级已创建：#1 八年级(2)班" in out
    code, out, _ = _run(capsys, ["--home", str(home), "student", "add", "--class-id", "1", "--name", "化名同学"])
    assert code == 0 and "学生已添加：#1 化名同学（学号 01，班级 #1）" in out
    code, out, _ = _run(capsys, ["--home", str(home), "student", "add", "--class-id", "1", "--name", "第二位", "--no", "S02"])
    assert code == 0 and "学号 S02" in out
    code, out, _ = _run(capsys, ["--home", str(home), "student", "list", "--class-id", "1"])
    assert code == 0 and "化名同学" in out and "第二位" in out and "S02" in out
    code, out, _ = _run(capsys, ["--home", str(home), "class", "list"])
    assert code == 0 and "八年级(2)班" in out and "学生 2 名" in out
    code, out, err = _run(capsys, ["--home", str(home), "student", "add", "--class-id", "99", "--name", "某人"])
    assert code == 2 and "班级不存在" in err
    code, out, err = _run(capsys, ["--home", str(home), "student", "add", "--class-id", "1", "--name", "重复学号", "--no", "S02"])
    assert code == 2 and "已存在" in err


def test_grade_paper_and_report_commands(tmp_path: Path, capsys):
    home = tmp_path / "home"
    out_dir = tmp_path / "out"
    assert main(["--home", str(home), "seed-demo", "--date", "2026-12-25"]) == 0
    capsys.readouterr()

    code, out, _ = _run(capsys, ["--home", str(home), "grade", "--set", "1=correct,2=错", "--date", "2026-12-25"])
    assert code == 0 and "已录入 2 条结果（答对 1 / 答错 1）" in out
    assert "卡片 #1: 答对" in out and "卡片 #2: 答错" in out

    papers_dir = out_dir / "papers"
    code, out, _ = _run(
        capsys, ["--home", str(home), "paper", "weekly", "--class-id", "1", "--date", "2026-12-25",
                 "--size", "8", "--out", str(papers_dir)]
    )
    assert code == 0 and "本周共生成 6 份复习卷" in out
    pdfs = sorted(papers_dir.glob("*.pdf"))
    assert len(pdfs) == 6
    assert "未生成个人卷的学生" in out and "何若溪" in out

    code, out, _ = _run(
        capsys, ["--home", str(home), "paper", "personal", "--class-id", "1", "--student-id", "6",
                 "--date", "2026-12-25", "--out", str(papers_dir)]
    )
    assert code == 2 and "个人错题" in out + _  # 何若溪没有个人错题

    reports_dir = out_dir / "reports"
    code, out, _ = _run(
        capsys, ["--home", str(home), "report", "class", "--class-id", "1", "--date", "2026-12-25",
                 "--out", str(reports_dir)]
    )
    assert code == 0 and "学情报告 PDF（1 页）" in out and "错题共 24 题" in out
    assert list(reports_dir.glob("report_class1_2026-12-25.pdf"))
    assert list(reports_dir.glob("report_class1_2026-12-25.md"))


def test_intake_and_drafts_commands(tmp_path: Path, capsys, corpora_dir: Path):
    home = tmp_path / "home"
    assert main(["--home", str(home), "init"]) == 0
    capsys.readouterr()
    # 建一个班级（CLI 暂无建班命令，测试中直接用数据层创建；实际可由 seed-demo 或脚本完成）
    from wengu.cards.repository import create_class
    from wengu.db import connect

    conn = connect(home / "wengu.db")
    with conn:
        class_id = create_class(conn, "录入测试班")
    conn.close()

    page = corpora_dir / "scans" / "sample_chinese_01.png"
    code, out, err = _run(capsys, ["--home", str(home), "intake", str(page), "--class-id", str(class_id),
                                   "--ocr", "sidecar"])
    assert code == 0 and "切出 5 块" in out and "已入队" in out and err == ""
    code, out, _ = _run(capsys, ["--home", str(home), "intake", str(page), "--class-id", str(class_id),
                                 "--ocr", "sidecar"])
    assert code == 0 and "已存在，跳过重复处理" in out

    code, out, _ = _run(capsys, ["--home", str(home), "drafts", "list"])
    assert code == 0 and "共 5 条" in out and "1. 补写诗句" in out

    code, out, err = _run(
        capsys,
        ["--home", str(home), "drafts", "confirm", "1", "--stem", "1. 补写诗句：海内存知己，__________。",
         "--answer", "天涯若比邻", "--cause", "knowledge_gap", "--point", "语文/古诗文/古诗文默写",
         "--difficulty", "2", "--date", "2026-12-20"],
    )
    assert code == 0 and "已确认入库为错题卡片 #1" in out, err
    code, out, _ = _run(capsys, ["--home", str(home), "drafts", "list", "--status", "confirmed"])
    assert code == 0 and "共 1 条" in out
    code, out, _ = _run(capsys, ["--home", str(home), "drafts", "reject", "2"])
    assert code == 0 and "已标记为忽略" in out
    code, out, err = _run(capsys, ["--home", str(home), "drafts", "reject", "2"])
    assert code == 2 and "不能忽略" in err
    code, out, err = _run(
        capsys,
        ["--home", str(home), "drafts", "confirm", "3", "--stem", "题干", "--answer", "答案",
         "--cause", "knowledge_gap", "--point", "不存在的知识点"],
    )
    assert code == 2 and "找不到知识点" in err
    code, out, _ = _run(capsys, ["--home", str(home), "drafts", "list"])
    assert "共 3 条" in out  # 第 3 条确认失败后仍为 pending

    # 未安装 sidecar 初稿的文件 → 明确提示且返回 2
    import shutil

    orphan = tmp_path / "orphan.png"
    shutil.copyfile(corpora_dir / "scans" / "sample_math_01.png", orphan)
    code, out, err = _run(capsys, ["--home", str(home), "intake", str(orphan), "--class-id", str(class_id),
                                   "--ocr", "sidecar"])
    assert code == 2 and "OCR 引擎不可用" in err and "sidecar" in err
    code, out, err = _run(capsys, ["--home", str(home), "intake", str(page), "--class-id", str(class_id),
                                   "--ocr", "no-such-engine"])
    assert code == 2 and "未知 OCR 引擎" in err


def test_grade_undo_last_command(tmp_path: Path, capsys):
    home = tmp_path / "home"
    assert main(["--home", str(home), "seed-demo", "--date", "2026-12-25"]) == 0
    capsys.readouterr()

    # 没有批量提交记录时明确报错
    code, out, err = _run(capsys, ["--home", str(home), "grade", "--undo-last"])
    assert code == 2 and "没有可撤销" in err

    code, out, _ = _run(capsys, ["--home", str(home), "cards", "list", "--class-id", "1", "--json"])
    before = {c["id"]: c for c in json.loads(out)}
    assert before[1]["mastery"] == 0

    code, out, _ = _run(capsys, ["--home", str(home), "grade", "--set", "1=correct,2=错", "--date", "2026-12-25"])
    assert code == 0 and "已录入 2 条结果" in out
    code, out, _ = _run(capsys, ["--home", str(home), "cards", "list", "--class-id", "1", "--json"])
    graded = {c["id"]: c for c in json.loads(out)}
    assert graded[1]["due_date"] == "2026-12-26"
    assert graded[1]["total_reviews"] == before[1]["total_reviews"] + 1
    assert graded[2]["due_date"] == "2026-12-26"
    assert graded[2]["total_reviews"] == before[2]["total_reviews"] + 1
    assert graded[1]["last_grade"] == "correct" and graded[2]["last_grade"] == "incorrect"

    code, out, err = _run(capsys, ["--home", str(home), "grade", "--undo-last"])
    assert code == 0 and "已撤销最近一次批量录入" in out and "共 2 张卡" in out, err
    assert "卡片 #1、#2" in out and "该批复习记录已删除" in out
    code, out, _ = _run(capsys, ["--home", str(home), "cards", "list", "--class-id", "1", "--json"])
    restored = {c["id"]: c for c in json.loads(out)}
    for card_id in (1, 2):
        assert restored[card_id] == before[card_id], (card_id, restored[card_id], before[card_id])

    # 重复撤销被拒绝
    code, out, err = _run(capsys, ["--home", str(home), "grade", "--undo-last"])
    assert code == 2 and "已经撤销" in err


def test_eval_corpora_and_simulate_commands(tmp_path: Path, capsys, corpora_dir: Path):
    metrics_path = tmp_path / "metrics.json"
    code, out, err = _run(
        capsys, ["eval-corpora", "--corpora", str(corpora_dir), "--ocr", "sidecar", "--out", str(metrics_path)]
    )
    assert code == 0 and "F1=1.0" in out and "通过" in out and err == ""
    metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    assert metrics["passed"] is True and metrics["engine"] == "sidecar"
    assert metrics["aggregate"]["expected_regions"] == 16

    code, out, err = _run(capsys, ["eval-corpora", "--ocr", "missing"])
    assert code == 2 and "未知 OCR 引擎" in err

    sim_path = tmp_path / "sim.json"
    code, out, err = _run(capsys, ["simulate", "--weeks", "12", "--out", str(sim_path)])
    assert code == 0 and "学期仿真" in out and "检查结果" in out and err == ""
    sim = json.loads(sim_path.read_text(encoding="utf-8"))
    assert sim["weeks"] == 12 and sim["event_count"] > 100
    assert all(value for key, value in sim["summary"]["checks"].items() if isinstance(value, bool))


def test_demo_command_creates_all_artifacts(tmp_path: Path, capsys):
    out_dir = tmp_path / "demo"
    code, out, err = _run(capsys, ["demo", "--out", str(out_dir)])
    assert code == 0 and "演示流程已完成" in out and err == ""
    assert "错题卡片 28 张" in out and "待校对草稿 12 条" in out
    assert "学情报告（1 页）" in out
    summary = json.loads((out_dir / "demo_summary.json").read_text(encoding="utf-8"))
    assert summary["cards"]["total"] == 28 and len(summary["papers"]) == 6
    assert summary["corpora_metrics"]["passed"] is True
    assert (out_dir / "DEMO_SUMMARY.md").exists()


def test_cards_edit_and_drafts_undo_commands(tmp_path: Path, capsys, corpora_dir: Path):
    home = tmp_path / "home"
    assert main(["--home", str(home), "init"]) == 0
    capsys.readouterr()
    assert main(["--home", str(home), "class", "create", "--name", "一班"]) == 0
    capsys.readouterr()
    assert main(["--home", str(home), "class", "create", "--name", "二班"]) == 0
    capsys.readouterr()
    assert main(["--home", str(home), "student", "add", "--class-id", "1", "--name", "张三"]) == 0
    capsys.readouterr()
    assert main(["--home", str(home), "student", "add", "--class-id", "2", "--name", "外班同学"]) == 0
    capsys.readouterr()

    page = corpora_dir / "scans" / "sample_chinese_01.png"
    code, out, err = _run(
        capsys, ["--home", str(home), "intake", str(page), "--class-id", "1", "--ocr", "sidecar"]
    )
    assert code == 0 and "切出 5 块" in out, err
    assert main(["--home", str(home), "drafts", "confirm", "1", "--stem", "第 1 题题干", "--answer", "答案一",
                 "--cause", "knowledge_gap", "--point", "语文/古诗文/古诗文默写", "--difficulty", "2",
                 "--date", "2026-12-20"]) == 0
    capsys.readouterr()
    assert main(["--home", str(home), "drafts", "confirm", "2", "--stem", "第 2 题题干", "--answer", "答案二",
                 "--cause", "misread", "--date", "2026-12-21"]) == 0
    capsys.readouterr()

    # 编辑卡片内容字段
    code, out, err = _run(
        capsys,
        ["--home", str(home), "cards", "edit", "--id", "1", "--stem", "改后的题干", "--answer", "改后的答案",
         "--analysis", "补充解析", "--cause", "calculation", "--difficulty", "5", "--clear-points"],
    )
    assert code == 0 and "卡片 #1 已更新" in out and "错因=计算错误" in out and "难度=5" in out, err
    assert "知识点=未标注知识点" in out
    code, out, _ = _run(
        capsys,
        ["--home", str(home), "cards", "edit", "--id", "1", "--point", "英语/语法/一般现在时"],
    )
    assert code == 0 and "知识点=英语/语法/一般现在时" in out
    # 修改归属：个人 ↔ 班级共性；跨班学生被拒绝
    code, out, _ = _run(capsys, ["--home", str(home), "cards", "edit", "--id", "1", "--student", "1"])
    assert code == 0 and "归属=学生 #1" in out
    code, out, err = _run(capsys, ["--home", str(home), "cards", "edit", "--id", "1", "--student", "2"])
    assert code == 2 and "不属于该班级" in err
    code, out, _ = _run(capsys, ["--home", str(home), "cards", "edit", "--id", "1", "--common"])
    assert code == 0 and "归属=班级共性" in out
    code, out, _ = _run(capsys, ["--home", str(home), "cards", "list", "--class-id", "1", "--json"])
    cards = json.loads(out)
    edited = next(c for c in cards if c["id"] == 1)
    assert edited["stem"] == "改后的题干" and edited["answer"] == "改后的答案"
    assert edited["analysis"] == "补充解析" and edited["difficulty"] == 5
    assert edited["cause"] == "calculation" and edited["primary_point_path"] == "英语/语法/一般现在时"
    assert edited["student_id"] is None

    # 参数与数据校验
    code, out, err = _run(capsys, ["--home", str(home), "cards", "edit", "--id", "1"])
    assert code == 2 and "至少指定一个" in err
    code, out, err = _run(capsys, ["--home", str(home), "cards", "edit", "--id", "1", "--point", "数学/数与代数/有理数运算", "--clear-points"])
    assert code == 2 and "不能同时使用" in err
    code, out, err = _run(capsys, ["--home", str(home), "cards", "edit", "--id", "1", "--cause", "lazy"])
    assert code == 2 and "未知错因" in err
    code, out, err = _run(capsys, ["--home", str(home), "cards", "edit", "--id", "1", "--difficulty", "9"])
    assert code == 2 and "难度" in err
    code, out, err = _run(capsys, ["--home", str(home), "cards", "edit", "--id", "1", "--point", "不存在的知识点"])
    assert code == 2 and "找不到知识点" in err
    code, out, err = _run(capsys, ["--home", str(home), "cards", "edit", "--id", "999", "--stem", "x"])
    assert code == 2 and "错题卡片不存在" in err

    # 撤销最近一次确认：草稿 #2 恢复待校对，卡片 #2 被删除
    code, out, err = _run(capsys, ["--home", str(home), "drafts", "undo"])
    assert code == 0 and "已撤销最近一次确认" in out and "草稿 #2" in out and "卡片 #2 已删除" in out, err
    code, out, _ = _run(capsys, ["--home", str(home), "drafts", "list"])
    assert "共 4 条" in out
    code, out, _ = _run(capsys, ["--home", str(home), "cards", "list", "--class-id", "1", "--json"])
    assert [c["id"] for c in json.loads(out)] == [1]

    # 按 id 撤销草稿 #1；重复撤销报错；无可撤销时报错
    code, out, err = _run(capsys, ["--home", str(home), "drafts", "undo", "1"])
    assert code == 0 and "已撤销草稿 #1 的确认" in out and "卡片 #1 已删除" in out, err
    code, out, _ = _run(capsys, ["--home", str(home), "drafts", "list"])
    assert "共 5 条" in out
    code, out, _ = _run(capsys, ["--home", str(home), "cards", "list", "--class-id", "1", "--json"])
    assert json.loads(out) == []
    code, out, err = _run(capsys, ["--home", str(home), "drafts", "undo", "1"])
    assert code == 2 and "不是已确认状态" in err
    code, out, err = _run(capsys, ["--home", str(home), "drafts", "undo"])
    assert code == 2 and "没有可撤销" in err

    # 已有复习记录的卡片不可撤销
    assert main(["--home", str(home), "drafts", "confirm", "3", "--stem", "第 3 题题干", "--answer", "答案三",
                 "--cause", "expression", "--date", "2026-12-22"]) == 0
    capsys.readouterr()
    assert main(["--home", str(home), "grade", "--set", "3=correct", "--date", "2026-12-25"]) == 0
    capsys.readouterr()
    code, out, err = _run(capsys, ["--home", str(home), "drafts", "undo", "3"])
    assert code == 2 and "已有复习记录" in err


def test_backup_restore_and_export_commands(tmp_path: Path, capsys):
    home = tmp_path / "home"
    out_dir = tmp_path / "out"
    assert main(["--home", str(home), "seed-demo", "--date", "2026-12-25"]) == 0
    capsys.readouterr()

    # 备份
    backup_dir = tmp_path / "bk"
    code, out, err = _run(capsys, ["--home", str(home), "backup", "--out", str(backup_dir), "--name", "full"])
    assert code == 0 and "备份完成" in out and "完整性校验 ok" in out and "错题卡片 24" in out, err
    backup_file = backup_dir / "full.db"
    assert backup_file.exists() and backup_file.stat().st_size > 0
    code, out, err = _run(capsys, ["--home", str(home), "backup", "--out", str(backup_dir), "--name", "full"])
    assert code == 2 and "已存在" in err

    # 改坏数据后恢复：无 --force 拒绝；有 --force 自动备份当前数据并恢复
    assert main(["--home", str(home), "cards", "edit", "--id", "1", "--stem", "被改坏的题干"]) == 0
    capsys.readouterr()
    code, out, err = _run(capsys, ["--home", str(home), "restore", str(backup_file)])
    assert code == 2 and "--force" in err
    code, out, err = _run(capsys, ["--home", str(home), "restore", str(backup_file), "--force"])
    assert code == 0 and "恢复完成" in out and "覆盖前已自动备份原数据库" in out, err
    assert "错题卡片 24" in out
    safety_backups = list((home / "backups").glob("wengu_backup_*.db"))
    assert len(safety_backups) == 1
    code, out, _ = _run(capsys, ["--home", str(home), "cards", "list", "--class-id", "1", "--json"])
    restored = {c["id"]: c for c in json.loads(out)}
    assert restored[1]["stem"] != "被改坏的题干"

    # 导出 JSON
    json_dir = out_dir / "json"
    code, out, err = _run(
        capsys, ["--home", str(home), "export", "--class-id", "1", "--format", "json", "--out", str(json_dir)]
    )
    assert code == 0 and "导出完成（JSON）" in out and "学生 8 名" in out and "错题卡片 24 张" in out, err
    payload = json.loads((json_dir / "class1_export.json").read_text(encoding="utf-8"))
    assert payload["class"]["name"] == "七年级(3)班"
    assert payload["counts"] == {"students": 8, "cards": 24, "reviews": 48}
    assert len(payload["reviews"]) == 48

    # 导出 CSV：默认输出到 <home>/exports
    code, out, err = _run(capsys, ["--home", str(home), "export", "--class-id", "1"])
    assert code == 0 and "导出完成（CSV）" in out, err
    cards_csv = home / "exports" / "class1_cards.csv"
    reviews_csv = home / "exports" / "class1_reviews.csv"
    assert cards_csv.exists() and reviews_csv.exists()
    assert cards_csv.read_bytes().startswith(b"\xef\xbb\xbf")
    assert len(cards_csv.read_text(encoding="utf-8-sig").splitlines()) == 25  # 表头 + 24 张卡片

    # 错误路径
    code, out, err = _run(capsys, ["--home", str(home), "export", "--class-id", "999"])
    assert code == 2 and "班级不存在" in err
    code, out, err = _run(capsys, ["--home", str(tmp_path / "fresh"), "backup"])
    assert code == 2 and "数据库不存在" in err
    bad_file = tmp_path / "bad.db"
    bad_file.write_text("not sqlite", encoding="utf-8")
    code, out, err = _run(capsys, ["--home", str(home), "restore", str(bad_file), "--force"])
    assert code == 2 and "不是有效的 SQLite" in err


def test_module_entrypoint_via_subprocess(project_root: Path):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(project_root) + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run(
        [sys.executable, "-m", "wengu", "--version"],
        cwd=str(project_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
    )
    assert result.returncode == 0
    assert f"wengu {__version__}" in result.stdout
    result = subprocess.run(
        [sys.executable, "-m", "wengu", "--help"],
        cwd=str(project_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
    )
    assert result.returncode == 0 and "intake" in result.stdout and "paper" in result.stdout
