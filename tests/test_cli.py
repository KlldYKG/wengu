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
