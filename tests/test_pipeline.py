"""图像 pipeline 测试：倾斜矫正、切题、OCR 插件替换、录入幂等与失败回滚、指标。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from wengu.cards.repository import get_draft
from wengu.cards.service import confirm_draft, reject_draft
from wengu.models import DraftStatus
from wengu.pipeline.contracts import BBox, OCREngine, OCREngineUnavailable, OCRResult, Segmenter
from wengu.pipeline.intake import intake_scan, resolve_crop_path
from wengu.pipeline.metrics import (
    char_error_rate,
    evaluate_corpora,
    levenshtein_distance,
    match_boxes,
    normalize_text,
)
from wengu.pipeline.ocr import (
    ENGINE_DESCRIPTIONS,
    ENGINE_FACTORIES,
    SidecarTextEngine,
    available_engines,
    create_engine,
    register_engine,
)
from wengu.pipeline.preprocess import deskew, load_image
from wengu.pipeline.segmenter import ProjectionSegmenter

PAGE_STEMS = ("sample_math_01", "sample_chinese_01", "sample_english_01")


# ---------------------------------------------------------------------------
# 基础算法
# ---------------------------------------------------------------------------
def test_ocr_engine_registry_supports_switching_and_custom_engines():
    assert {"sidecar", "tesseract", "paddleocr"}.issubset(set(available_engines()))
    assert create_engine("tesseract").name == "tesseract"
    assert create_engine("paddleocr").name == "paddleocr"
    assert create_engine("sidecar").name == "sidecar"
    with pytest.raises(ValueError, match="未知 OCR 引擎"):
        create_engine("does-not-exist")


def test_sidecar_engine_requires_context():
    engine = SidecarTextEngine()
    with pytest.raises(OCREngineUnavailable, match="source_path"):
        engine.recognize(Image.new("RGB", (40, 20), "white"), None)


def test_projection_segmenter_filters_noise_and_splits_blocks():
    segmenter = ProjectionSegmenter()
    blank = Image.new("RGB", (600, 400), "white")
    assert segmenter.segment(blank) == []

    # 纯噪点（少量 2×2 小点）不应被当成题目
    noisy = blank.copy()
    draw = ImageDraw.Draw(noisy)
    for x, y in ((50, 50), (300, 180), (520, 350), (120, 300)):
        draw.rectangle((x, y, x + 2, y + 2), fill=(60, 60, 60))
    assert segmenter.segment(noisy) == []

    # 两个题块：第一块 3 行（行距小），第二块 1 行（题间留白大）
    blocks = blank.copy()
    draw = ImageDraw.Draw(blocks)
    for row in range(3):
        y = 80 + row * 24
        draw.rectangle((100, y, 500, y + 14), fill=(20, 20, 20))
    draw.rectangle((100, 260, 420, 274), fill=(20, 20, 20))
    boxes = segmenter.segment(blocks)
    assert len(boxes) == 2
    assert boxes[0].y0 < boxes[1].y0
    assert boxes[0].width > 350 and boxes[1].width > 280
    assert 70 <= boxes[0].y0 <= 85 and 250 <= boxes[1].y0 <= 265
    # BBox 基础运算
    assert BBox(0, 0, 10, 10).iou(BBox(0, 0, 10, 10)) == 1.0
    assert BBox(0, 0, 10, 10).iou(BBox(20, 20, 30, 30)) == 0.0
    with pytest.raises(ValueError):
        BBox(5, 5, 1, 1)


def test_deskew_and_segmentation_on_corpora_pages(corpora_dir: Path):
    segmenter = ProjectionSegmenter()
    for stem in PAGE_STEMS:
        page = corpora_dir / "scans" / f"{stem}.png"
        expected = json.loads(page.with_suffix(".expected.json").read_text(encoding="utf-8"))
        rgb = load_image(page)
        corrected, angle = deskew(rgb)
        expected_correction = float(expected["expected_correction_deg"])
        assert abs(angle - expected_correction) <= 0.5, f"{stem}: {angle} vs {expected_correction}"
        expected_boxes = [BBox.from_list(q["bbox"]) for q in expected["expected_questions"]]
        predicted = segmenter.segment(corrected)
        assert len(predicted) == len(expected_boxes), f"{stem}: {len(predicted)} != {len(expected_boxes)}"
        matches = match_boxes(expected_boxes, predicted, 0.5)
        assert len(matches) == len(expected_boxes)
        # 每个预测框只与一个标注框匹配（一一对应）
        assert len({m[1] for m in matches}) == len(matches)
        assert min(m[2] for m in matches) >= 0.5


# ---------------------------------------------------------------------------
# 指标函数
# ---------------------------------------------------------------------------
def test_text_and_matching_metrics():
    assert normalize_text(" 1. 计算：\n 1 + 1 ") == "1.计算：1+1"
    assert levenshtein_distance("kitten", "sitting") == 3
    assert levenshtein_distance("", "abc") == 3
    assert levenshtein_distance("abc", "") == 3
    assert levenshtein_distance("温故而知新", "温故知新") == 1
    assert levenshtein_distance("相同", "相同") == 0
    assert char_error_rate("abcd", "abcd") == 0.0
    assert char_error_rate("abcd", "abxd") == pytest.approx(0.25)
    assert char_error_rate("", "") == 0.0
    assert char_error_rate("", "abc") == 1.0

    expected = [BBox(0, 0, 10, 10), BBox(0, 20, 10, 30)]
    predicted = [BBox(0, 0, 10, 10), BBox(0, 20, 10, 30)]
    assert match_boxes(expected, predicted) == [(0, 0, 1.0), (1, 1, 1.0)]
    # 贪心一对一：两个标注框都争抢同一个预测框时，只有一个能匹配
    greedy = match_boxes(expected, [BBox(0, 0, 10, 10), BBox(0, 100, 10, 110)])
    assert len(greedy) == 1 and greedy[0] == (0, 0, 1.0)


def test_evaluate_corpora_passes_thresholds_with_sidecar(corpora_dir: Path):
    report = evaluate_corpora(corpora_dir, engine_name="sidecar")
    agg = report["aggregate"]
    assert report["passed"] is True
    assert report["ocr_available"] is True
    assert agg["pages"] == 3
    assert agg["expected_regions"] == 16
    assert agg["predicted_regions"] == 16
    assert agg["matched_regions"] == 16
    assert agg["segment_f1"] >= 0.90
    assert agg["segment_precision"] >= 0.90 and agg["segment_recall"] >= 0.90
    assert agg["ocr_char_accuracy"] == 1.0  # sidecar 模拟初稿：仅验证链路，不代表真实 OCR
    assert agg["skew_max_abs_error_deg"] <= 0.75
    assert all(page["f1"] >= 0.9 for page in report["pages"])
    assert all(value is True for value in report["checks"].values())
    with pytest.raises(ValueError, match="未知 OCR 引擎"):
        evaluate_corpora(corpora_dir, engine_name="missing-engine")
    with pytest.raises(FileNotFoundError):
        evaluate_corpora(corpora_dir / "not-a-dir", engine_name="sidecar")


# ---------------------------------------------------------------------------
# 录入流水线
# ---------------------------------------------------------------------------
def test_intake_scan_creates_queue_and_is_idempotent(conn, classroom, settings, corpora_dir: Path):
    page = corpora_dir / "scans" / "sample_math_01.png"
    class_id = classroom["class_id"]
    first = intake_scan(conn, page, class_id=class_id, settings=settings, engine_name="sidecar")
    assert first.skipped_existing is False
    assert first.engine == "sidecar" and first.segment_count == 6 and len(first.draft_ids) == 6
    assert abs(first.skew_angle - (-1.6)) <= 0.5

    rows = conn.execute("SELECT * FROM ocr_drafts ORDER BY id").fetchall()
    assert len(rows) == 6
    for index, row in enumerate(rows):
        assert row["status"] == "pending" and row["batch_id"] == first.batch_id
        assert row["region_index"] == index
        assert row["ocr_text"].startswith(f"{index + 1}. ")
        assert row["engine"] == "sidecar" and row["ocr_confidence"] is None
        crop_path = resolve_crop_path(settings, row["crop_path"])
        assert crop_path.exists() and crop_path.is_file()
        assert settings.crops_dir in crop_path.parents

    # 同一图片、同一引擎再次处理 → 幂等跳过，不重复生成草稿
    second = intake_scan(conn, page, class_id=class_id, settings=settings, engine_name="sidecar")
    assert second.skipped_existing is True
    assert second.batch_id == first.batch_id and second.draft_ids == first.draft_ids
    assert conn.execute("SELECT COUNT(*) FROM ocr_batches").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM ocr_drafts").fetchone()[0] == 6

    # force=True → 替换旧批次，草稿总数仍为 6
    forced = intake_scan(conn, page, class_id=class_id, settings=settings, engine_name="sidecar", force=True)
    assert forced.skipped_existing is False and forced.batch_id != first.batch_id
    assert len(forced.draft_ids) == 6
    assert conn.execute("SELECT COUNT(*) FROM ocr_batches").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM ocr_drafts").fetchone()[0] == 6


def test_intake_scan_switching_engine_does_not_change_upper_layer(conn, classroom, settings, corpora_dir: Path):
    calls: list[int] = []

    class FakeEngine(OCREngine):
        name = "fake-ocr"

        def recognize(self, image, context=None):
            assert context is not None
            calls.append(context.region_index)
            return OCRResult(text=f"假引擎初稿 #{context.region_index}", confidence=0.75, engine=self.name)

    register_engine("fake-ocr", FakeEngine, "测试用假引擎")
    try:
        report = intake_scan(
            conn,
            corpora_dir / "scans" / "sample_chinese_01.png",
            class_id=classroom["class_id"],
            settings=settings,
            engine_name="fake-ocr",
        )
        assert report.segment_count == 5 and calls == [0, 1, 2, 3, 4]
        drafts = conn.execute("SELECT * FROM ocr_drafts ORDER BY region_index").fetchall()
        assert [d["ocr_text"] for d in drafts] == [f"假引擎初稿 #{i}" for i in range(5)]
        assert all(d["engine"] == "fake-ocr" and d["ocr_confidence"] == 0.75 for d in drafts)
    finally:
        ENGINE_FACTORIES.pop("fake-ocr", None)
        ENGINE_DESCRIPTIONS.pop("fake-ocr", None)


def test_intake_scan_failure_leaves_no_partial_state(conn, classroom, settings, tmp_path: Path, corpora_dir: Path):
    class_id = classroom["class_id"]
    # 复制图片但不复制 .ocr.json → sidecar 无法识别，应整体失败且不留下草稿/裁切图
    orphan_image = tmp_path / "no_sidecar.png"
    shutil.copyfile(corpora_dir / "scans" / "sample_math_01.png", orphan_image)
    with pytest.raises(OCREngineUnavailable, match="sidecar"):
        intake_scan(conn, orphan_image, class_id=class_id, settings=settings, engine_name="sidecar")
    assert conn.execute("SELECT COUNT(*) FROM ocr_batches").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM ocr_drafts").fetchone()[0] == 0
    assert list(settings.crops_dir.glob("*.png")) == []

    # 未知引擎在写库前即报错
    with pytest.raises(ValueError, match="未知 OCR 引擎"):
        intake_scan(conn, corpora_dir / "scans" / "sample_math_01.png", class_id=class_id, settings=settings,
                    engine_name="nope")
    assert conn.execute("SELECT COUNT(*) FROM ocr_batches").fetchone()[0] == 0
    # 不存在的班级
    with pytest.raises(ValueError, match="班级不存在"):
        intake_scan(conn, corpora_dir / "scans" / "sample_math_01.png", class_id=9999, settings=settings)
    # 不存在的图片
    with pytest.raises(FileNotFoundError, match="找不到扫描图片"):
        intake_scan(conn, tmp_path / "missing.png", class_id=class_id, settings=settings)


def test_resolve_crop_path_rejects_traversal(settings):
    inside = resolve_crop_path(settings, "crops/abc.png")
    assert inside == (settings.home / "crops" / "abc.png").resolve()
    with pytest.raises(ValueError, match="非法"):
        resolve_crop_path(settings, "../outside.png")
    with pytest.raises(ValueError, match="非法"):
        resolve_crop_path(settings, "crops/../../outside.png")


def test_intake_force_allows_rejected_batch_but_refuses_confirmed_drafts(conn, classroom, settings, corpora_dir):
    page = corpora_dir / "scans" / "sample_math_01.png"
    class_id = classroom["class_id"]
    point_id = classroom["points"]["数学/数与代数/有理数运算"]

    first = intake_scan(conn, page, class_id=class_id, settings=settings, engine_name="sidecar")
    # 只有被忽略/待校对的草稿时允许强制重跑（旧裁切图应被清理）
    reject_draft(conn, first.draft_ids[0])
    forced = intake_scan(conn, page, class_id=class_id, settings=settings, engine_name="sidecar", force=True)
    assert forced.skipped_existing is False and forced.batch_id != first.batch_id
    assert len(forced.draft_ids) == 6
    assert conn.execute("SELECT COUNT(*) FROM ocr_drafts").fetchone()[0] == 6
    assert len(list(settings.crops_dir.glob("*.png"))) == 6

    # 一旦存在已确认草稿，强制重跑必须被拒绝，且不破坏草稿、卡片、裁切图
    confirmed_draft_id = forced.draft_ids[0]
    card_id = confirm_draft(
        conn,
        confirmed_draft_id,
        stem="1. 计算：(-3) + 7 - (-2) = ______。",
        answer="6",
        cause="calculation",
        knowledge_point_ids=[point_id],
        reviewed_on="2026-12-20",
    )
    crops_before = sorted(path.name for path in settings.crops_dir.glob("*.png"))
    with pytest.raises(ValueError, match="已确认的校对草稿"):
        intake_scan(conn, page, class_id=class_id, settings=settings, engine_name="sidecar", force=True)

    draft = get_draft(conn, confirmed_draft_id)
    assert draft.status is DraftStatus.CONFIRMED and draft.confirmed_card_id == card_id
    assert conn.execute("SELECT COUNT(*) FROM ocr_drafts").fetchone()[0] == 6
    assert conn.execute("SELECT COUNT(*) FROM ocr_batches").fetchone()[0] == 1
    assert sorted(path.name for path in settings.crops_dir.glob("*.png")) == crops_before


def test_intake_force_removes_orphan_crops_when_new_segmentation_has_fewer_blocks(
    conn, classroom, settings, corpora_dir
):
    class SingleBlockSegmenter(Segmenter):
        name = "first-block-only"

        def segment(self, image):
            return ProjectionSegmenter().segment(image)[:1]

    page = corpora_dir / "scans" / "sample_math_01.png"
    class_id = classroom["class_id"]
    first = intake_scan(conn, page, class_id=class_id, settings=settings, engine_name="sidecar")
    assert len(first.draft_ids) == 6 and len(list(settings.crops_dir.glob("*.png"))) == 6

    forced = intake_scan(
        conn, page, class_id=class_id, settings=settings, engine_name="sidecar",
        force=True, segmenter=SingleBlockSegmenter(),
    )
    assert forced.segment_count == 1 and len(forced.draft_ids) == 1
    rows = conn.execute("SELECT * FROM ocr_drafts").fetchall()
    assert len(rows) == 1 and rows[0]["status"] == "pending"
    crop_files = list(settings.crops_dir.glob("*.png"))
    assert len(crop_files) == 1
    assert resolve_crop_path(settings, rows[0]["crop_path"]) == crop_files[0].resolve()
