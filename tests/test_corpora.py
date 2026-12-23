"""语料库与示例数据测试：标注完整性、版权自造声明、指标阈值、示例数据分布。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from wengu.cards import repository as repo
from wengu.cards.tags import load_label_pack
from wengu.demo import DEMO_STUDENTS, run_demo, seed_demo
from wengu.models import Cause
from wengu.pipeline.metrics import evaluate_corpora
from wengu.scheduler.service import due_queue, get_schedule

PAGE_STEMS = ["sample_chinese_01", "sample_english_01", "sample_math_01"]


def _label_paths() -> set[str]:
    pack = load_label_pack()
    paths: set[str] = set()

    def walk(nodes, prefix=""):
        for node in nodes:
            path = f"{prefix}/{node['name']}" if prefix else node["name"]
            paths.add(path)
            walk(node.get("children", []), path)

    walk(pack["knowledge"])
    return paths


def test_corpora_has_three_pages_and_complete_annotations(corpora_dir: Path):
    scans = corpora_dir / "scans"
    pages = sorted(p.name for p in scans.glob("*.png"))
    assert pages == [f"{stem}.png" for stem in PAGE_STEMS]

    label_paths = _label_paths()
    pack_causes = {c["value"]: c["label"] for c in load_label_pack()["causes"]}
    assert pack_causes == {c.value: c.label for c in Cause}

    total_questions = 0
    for stem in PAGE_STEMS:
        expected = json.loads((scans / f"{stem}.expected.json").read_text(encoding="utf-8"))
        ocr = json.loads((scans / f"{stem}.ocr.json").read_text(encoding="utf-8"))
        assert "自编" in expected["copyright"] and "不来自任何商业试卷" in expected["copyright"]
        assert expected["render_width"] == 900 and expected["render_height"] == 1273
        assert expected["expected_correction_deg"] == pytest.approx(-expected["render_rotation_deg"])
        assert abs(expected["render_rotation_deg"]) <= 4.0
        questions = expected["expected_questions"]
        assert len(questions) >= 5
        total_questions += len(questions)

        assert len(ocr["regions"]) == len(questions)
        for index, (question, region) in enumerate(zip(questions, ocr["regions"])):
            assert region["index"] == index and region["text"].strip()
            assert question["no"] == str(index + 1)
            x0, y0, x1, y1 = question["bbox"]
            assert 0 <= x0 < x1 <= 900 and 0 <= y0 < y1 <= 1273
            assert question["text"].strip() and question["answer"].strip()
            assert question["knowledge_point"] in label_paths, question["knowledge_point"]
            assert question["cause"] in pack_causes
            assert 1 <= question["difficulty"] <= 5
            # 标注文本与 sidecar 初稿（去空白）一致，保证 CER 计算基线正确
            assert "".join(question["text"].split()) == "".join(region["text"].split())
            # 题号顺序：标注框从上到下
            if index > 0:
                assert y0 > questions[index - 1]["bbox"][1]

        page_text = expected["page_ocr_text"]
        for question in questions:
            assert question["text"] in page_text

    assert total_questions == 16
    # 题目文本互不重复
    all_texts = []
    for stem in PAGE_STEMS:
        expected = json.loads((scans / f"{stem}.expected.json").read_text(encoding="utf-8"))
        all_texts.extend(q["text"] for q in expected["expected_questions"])
    assert len(set(all_texts)) == len(all_texts)

    metrics = evaluate_corpora(corpora_dir, engine_name="sidecar")
    assert metrics["passed"] is True
    assert metrics["aggregate"]["expected_regions"] == 16
    assert metrics["aggregate"]["segment_f1"] >= metrics["thresholds"]["segment_f1"]
    assert metrics["aggregate"]["ocr_char_accuracy"] >= metrics["thresholds"]["ocr_char_accuracy"]


def test_seed_demo_distribution_is_consistent_and_idempotent(conn):
    info = seed_demo(conn, as_of="2026-12-25")
    assert info["created"] is True
    assert info["cards_created"] == 24 and info["reviews_created"] == 48
    assert len(info["student_ids"]) == len(DEMO_STUDENTS) == 8
    class_id = info["class_id"]

    cards = repo.list_cards(conn, class_id=class_id)
    assert len(cards) == 24
    assert sum(1 for c in cards if c.student_id is None) == 12
    assert sum(1 for c in cards if c.student_id is not None) == 12
    assert sum(1 for c in cards if get_schedule(conn, c.id).mastered) == 3
    assert all(c.knowledge_points and c.answer for c in cards)
    assert {c.cause for c in cards} == {Cause.CALCULATION, Cause.KNOWLEDGE_GAP, Cause.MISREAD}

    # 组卷日 2026-12-25：共性卡到期 9 张，已掌握卡下次复习在 2027-01-15（本周不安排）
    common_due = due_queue(conn, class_id=class_id, as_of="2026-12-25", scope="common")
    assert len(common_due) == 9
    assert all(item.state.mastered is False for item in common_due)
    mastered_cards = [c for c in cards if get_schedule(conn, c.id).mastered]
    assert all(get_schedule(conn, c.id).due_date == "2027-01-15" for c in mastered_cards)
    personal_due = due_queue(conn, class_id=class_id, as_of="2026-12-25", scope="personal")
    assert len(personal_due) == 12
    assert sum(1 for c in cards if c.student_id is None and get_schedule(conn, c.id).interval_days == 0) == 4

    # 幂等：再次调用不重复写入
    again = seed_demo(conn, as_of="2026-12-25")
    assert again["created"] is False and again["class_id"] == class_id
    assert len(repo.list_cards(conn, class_id=class_id)) == 24
    assert len(repo.list_reviews(conn)) == 48


def test_run_demo_generates_complete_artifacts(tmp_path: Path):
    out = tmp_path / "demo"
    summary = run_demo(out, as_of="2026-12-25")
    assert summary["cards"]["total"] == 28
    assert summary["cards"]["common"] == 15 and summary["cards"]["personal"] == 13
    assert summary["reviews"] == 48
    assert summary["pending_drafts"] == 12
    assert len(summary["scan_batches"]) == 3
    assert sum(batch["segments"] for batch in summary["scan_batches"]) == 16
    assert len(summary["confirmed_drafts"]) == 4
    assert len(summary["papers"]) == 6
    assert sum(1 for p in summary["papers"] if p["kind"] == "common") == 1
    assert [p["student_name"] for p in summary["papers"] if p["kind"] == "personal"] == [
        "林小满", "周知远", "苏念慈", "陈一鸣", "赵清和"
    ]
    assert [s["name"] for s in summary["skipped_students"]] == ["何若溪", "沈星河", "方予安"]
    common_paper = next(p for p in summary["papers"] if p["kind"] == "common")
    assert common_paper["question_count"] == 10
    assert summary["report"]["page_count"] == 1
    assert summary["corpora_metrics"]["passed"] is True
    assert all(
        value for key, value in summary["simulation"]["checks"].items() if isinstance(value, bool)
    )

    for relative in ("wengu_demo_data/wengu.db", "DEMO_SUMMARY.md", "demo_summary.json",
                     "corpora_metrics.json", "simulation_summary.json"):
        assert (out / relative).exists(), relative
    for paper in summary["papers"]:
        assert Path(paper["pdf_path"]).exists() and Path(paper["pdf_path"]).suffix == ".pdf"
    assert Path(summary["report"]["pdf_path"]).exists() and Path(summary["report"]["md_path"]).exists()

    summary_text = (out / "DEMO_SUMMARY.md").read_text(encoding="utf-8")
    assert "端到端演示结果" in summary_text and "林小满" in summary_text
    assert "sidecar 模拟初稿，非真实 OCR" in summary_text
    assert "不包含学生排名" in Path(summary["report"]["md_path"]).read_text(encoding="utf-8")

    # 再次运行应清理并重建演示产物，不会因旧数据导致重复或失败
    second = run_demo(out, as_of="2026-12-25")
    assert second["cards"]["total"] == 28 and len(second["papers"]) == 6
    assert (out / ".wengu_demo_generated").exists()


def test_run_demo_refuses_unowned_non_empty_directory(tmp_path: Path):
    """安全回归：--out 指向教师已有资料的目录时不得删除或覆盖其文件。"""
    out = tmp_path / "teaching_materials"
    (out / "papers").mkdir(parents=True)
    (out / "reports").mkdir()
    keep_paper = out / "papers" / "期末复习卷.pdf"
    keep_paper.write_bytes(b"important-teacher-file")
    keep_report = out / "reports" / "成绩.xlsx"
    keep_report.write_bytes(b"important-report")

    with pytest.raises(ValueError, match="不是本工具生成的目录"):
        run_demo(out, as_of="2026-12-25")

    assert keep_paper.read_bytes() == b"important-teacher-file"
    assert keep_report.read_bytes() == b"important-report"
    assert not (out / "wengu_demo_data").exists()
    assert not (out / ".wengu_demo_generated").exists()

    # 空的已有目录是允许的；之后再次运行可正常重建
    empty_dir = tmp_path / "empty_out"
    empty_dir.mkdir()
    summary = run_demo(empty_dir, as_of="2026-12-25")
    assert summary["cards"]["total"] == 28
    assert (empty_dir / ".wengu_demo_generated").exists()
