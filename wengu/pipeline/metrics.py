"""语料库驱动质量（E 角色）：切题与 OCR 指标评估流水线。

指标定义：
- 切题命中：预测题块与标注题块一对一贪心匹配，IoU >= iou_threshold 记为命中；
  precision = 命中数 / 预测数，recall = 命中数 / 标注数，F1 = 2PR/(P+R)。
- 字符准确率：仅在被正确切出的题块（命中对）上计算：
  CER = 编辑距离(去空白) / 标注文本字符数，准确率 = 1 - 总编辑距离 / 总标注字符数。
- 倾斜矫正误差：|引擎施加的矫正角 - 标注的期望矫正角|（度）。

注意：sidecar 引擎返回的是语料库自带的“模拟 OCR 初稿”，其识别率 100% 只说明
接口与指标链路可复现；真实 OCR 质量必须用 tesseract / paddleocr 引擎实测。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from .contracts import BBox, OCRContext, OCREngineUnavailable, Segmenter
from .ocr import create_engine
from .preprocess import deskew, load_image
from .segmenter import ProjectionSegmenter

DEFAULT_THRESHOLDS: dict[str, float] = {
    "segment_f1": 0.90,
    "ocr_char_accuracy": 0.90,
    "skew_max_abs_error_deg": 0.75,
}


def normalize_text(text: str) -> str:
    """去掉所有空白（空格、换行、制表符），只比较可见字符。"""
    return "".join(str(text).split())


def levenshtein_distance(reference: str, hypothesis: str) -> int:
    """标准编辑距离（插入/删除/替换代价均为 1），滚动数组实现。"""
    if reference == hypothesis:
        return 0
    if not reference:
        return len(hypothesis)
    if not hypothesis:
        return len(reference)
    previous = list(range(len(hypothesis) + 1))
    for i, ref_char in enumerate(reference, start=1):
        current = [i] + [0] * len(hypothesis)
        for j, hyp_char in enumerate(hypothesis, start=1):
            cost = 0 if ref_char == hyp_char else 1
            current[j] = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost)
        previous = current
    return previous[-1]


def char_error_rate(reference: str, hypothesis: str) -> float:
    ref = normalize_text(reference)
    hyp = normalize_text(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    return levenshtein_distance(ref, hyp) / len(ref)


def match_boxes(
    expected: Sequence[BBox], predicted: Sequence[BBox], iou_threshold: float = 0.5
) -> list[tuple[int, int, float]]:
    """贪心一对一匹配：按 IoU 从高到低配对，返回 (expected_idx, predicted_idx, iou)。"""
    candidates: list[tuple[float, int, int]] = []
    for exp_index, exp_box in enumerate(expected):
        for pred_index, pred_box in enumerate(predicted):
            iou = exp_box.iou(pred_box)
            if iou >= iou_threshold:
                candidates.append((iou, exp_index, pred_index))
    candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
    used_expected: set[int] = set()
    used_predicted: set[int] = set()
    matches: list[tuple[int, int, float]] = []
    for iou, exp_index, pred_index in candidates:
        if exp_index in used_expected or pred_index in used_predicted:
            continue
        used_expected.add(exp_index)
        used_predicted.add(pred_index)
        matches.append((exp_index, pred_index, round(iou, 4)))
    return matches


def evaluate_corpora(
    corpora_dir: str | Path,
    *,
    engine_name: str = "sidecar",
    segmenter: Segmenter | None = None,
    thresholds: dict[str, float] | None = None,
    iou_threshold: float = 0.5,
) -> dict:
    """对 ``<corpora_dir>/scans/*.png`` 逐页评估并返回可 JSON 序列化的报告。"""
    corpora_root = Path(corpora_dir).resolve()
    scans_dir = corpora_root / "scans"
    pages = sorted(scans_dir.glob("*.png"))
    if not pages:
        raise FileNotFoundError(f"语料库中没有扫描样本：{scans_dir}")
    thresholds = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    segmenter = segmenter or ProjectionSegmenter()
    engine = create_engine(engine_name)

    page_reports: list[dict] = []
    ocr_available = True
    ocr_error: str | None = None
    total_expected = total_predicted = total_matched = 0
    total_edit_distance = total_reference_chars = 0
    skew_errors: list[float] = []
    mean_ious: list[float] = []

    for page in pages:
        expected_path = page.with_suffix(".expected.json")
        if not expected_path.exists():
            raise FileNotFoundError(f"样本 {page.name} 缺少标注文件 {expected_path.name}")
        expected = json.loads(expected_path.read_text(encoding="utf-8"))
        questions = expected.get("expected_questions", [])
        expected_boxes = [BBox.from_list(q["bbox"]) for q in questions]

        rgb = load_image(page)
        corrected, angle = deskew(rgb)
        predicted_boxes = segmenter.segment(corrected)
        matches = match_boxes(expected_boxes, predicted_boxes, iou_threshold)

        page_edit_distance = 0
        page_reference_chars = 0
        page_ocr_available = ocr_available
        page_ocr_texts: list[dict] = []
        if ocr_available:
            try:
                for exp_index, pred_index, iou in matches:
                    crop = corrected.crop(predicted_boxes[pred_index].as_tuple())
                    result = engine.recognize(crop, OCRContext(region_index=pred_index, source_path=page))
                    reference = questions[exp_index]["text"]
                    edit = levenshtein_distance(normalize_text(reference), normalize_text(result.text))
                    ref_chars = len(normalize_text(reference))
                    page_edit_distance += edit
                    page_reference_chars += ref_chars
                    page_ocr_texts.append(
                        {
                            "expected_index": exp_index,
                            "predicted_index": pred_index,
                            "iou": iou,
                            "edit_distance": edit,
                            "reference_chars": ref_chars,
                            "recognized_text": result.text,
                            "confidence": result.confidence,
                        }
                    )
            except OCREngineUnavailable as exc:
                ocr_available = False
                ocr_error = str(exc)
                page_ocr_available = False
                total_edit_distance = 0
                total_reference_chars = 0

        page_matched = len(matches)
        page_precision = page_matched / len(predicted_boxes) if predicted_boxes else 0.0
        page_recall = page_matched / len(expected_boxes) if expected_boxes else 0.0
        page_f1 = (
            2 * page_precision * page_recall / (page_precision + page_recall)
            if (page_precision + page_recall) > 0
            else 0.0
        )
        mean_iou = round(sum(m[2] for m in matches) / len(matches), 4) if matches else 0.0

        expected_correction = expected.get("expected_correction_deg")
        skew_abs_error = (
            round(abs(angle - float(expected_correction)), 4) if expected_correction is not None else None
        )
        if skew_abs_error is not None:
            skew_errors.append(skew_abs_error)

        total_expected += len(expected_boxes)
        total_predicted += len(predicted_boxes)
        total_matched += page_matched
        if ocr_available:
            total_edit_distance += page_edit_distance
            total_reference_chars += page_reference_chars
        mean_ious.append(mean_iou)
        page_reports.append(
            {
                "page": page.name,
                "subject": expected.get("subject"),
                "expected_regions": len(expected_boxes),
                "predicted_regions": len(predicted_boxes),
                "matched_regions": page_matched,
                "precision": round(page_precision, 4),
                "recall": round(page_recall, 4),
                "f1": round(page_f1, 4),
                "mean_iou": mean_iou,
                "correction_angle_deg": round(angle, 4),
                "expected_correction_deg": expected_correction,
                "skew_abs_error_deg": skew_abs_error,
                "ocr_available": page_ocr_available,
                "ocr_char_accuracy": (
                    round(1 - page_edit_distance / page_reference_chars, 4)
                    if page_ocr_available and page_reference_chars
                    else None
                ),
                "ocr_matches": page_ocr_texts,
            }
        )

    precision = total_matched / total_predicted if total_predicted else 0.0
    recall = total_matched / total_expected if total_expected else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) > 0 else 0.0
    char_accuracy = (
        round(1 - total_edit_distance / total_reference_chars, 4)
        if ocr_available and total_reference_chars
        else None
    )
    skew_max_error = round(max(skew_errors), 4) if skew_errors else None

    checks = {
        "segment_f1": f1 >= thresholds["segment_f1"],
        "ocr_char_accuracy": (
            bool(char_accuracy is not None and char_accuracy >= thresholds["ocr_char_accuracy"])
            if ocr_available
            else False
        ),
        "skew_max_abs_error_deg": (
            skew_max_error <= thresholds["skew_max_abs_error_deg"] if skew_max_error is not None else True
        ),
    }
    return {
        "corpora_dir": str(corpora_root),
        "engine": engine_name,
        "ocr_available": ocr_available,
        "ocr_error": ocr_error,
        "iou_threshold": iou_threshold,
        "pages": page_reports,
        "aggregate": {
            "pages": len(page_reports),
            "expected_regions": total_expected,
            "predicted_regions": total_predicted,
            "matched_regions": total_matched,
            "segment_precision": round(precision, 4),
            "segment_recall": round(recall, 4),
            "segment_f1": round(f1, 4),
            "mean_page_iou": round(sum(mean_ious) / len(mean_ious), 4) if mean_ious else 0.0,
            "ocr_available": ocr_available,
            "ocr_cer": round(total_edit_distance / total_reference_chars, 4)
            if ocr_available and total_reference_chars
            else None,
            "ocr_char_accuracy": char_accuracy,
            "ocr_reference_chars": total_reference_chars if ocr_available else None,
            "skew_max_abs_error_deg": skew_max_error,
        },
        "thresholds": thresholds,
        "checks": checks,
        "passed": all(checks.values()),
    }
