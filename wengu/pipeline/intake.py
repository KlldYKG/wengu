"""录入流水线编排（A 角色）：图像 → 预处理矫正 → 切题 → OCR 初稿 → 校对队列。

对外只暴露 ``intake_scan``；OCR 引擎与切题器均可通过接口替换。
幂等性：同一张图片（内容 SHA-256 相同）与同一引擎默认只处理一次，重复调用返回已有批次。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

from ..cards.repository import get_class
from ..config import Settings
from ..db import utc_now
from .contracts import BBox, OCRContext, OCREngineUnavailable, OCRResult, Segmenter
from .ocr import create_engine
from .preprocess import deskew, load_image
from .segmenter import ProjectionSegmenter


@dataclass(frozen=True)
class IntakeReport:
    batch_id: int
    source_image: str
    sha256: str
    engine: str
    segment_count: int
    draft_ids: tuple[int, ...]
    skew_angle: float
    skipped_existing: bool = False

    def to_dict(self) -> dict:
        data = asdict(self)
        data["draft_ids"] = list(self.draft_ids)
        return data


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def intake_scan(
    conn,
    image_path: str | Path,
    *,
    class_id: int,
    settings: Settings,
    engine_name: str = "sidecar",
    segmenter: Segmenter | None = None,
    do_deskew: bool = True,
    force: bool = False,
    created_at: str | None = None,
) -> IntakeReport:
    """处理一张扫描/拍照页并写入待校对队列。

    失败语义：若 OCR 引擎不可用，会在写数据库之前抛出 OCREngineUnavailable，
    不产生半成品草稿；已写出的切题裁切图会被清理。
    强制重跑（``force=True``）仅允许用于尚无“已确认”草稿的旧批次，避免破坏已入库卡片的来源追溯。
    """
    path = Path(image_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"找不到扫描图片：{path}")
    get_class(conn, class_id)
    settings.ensure_dirs()
    sha256 = file_sha256(path)
    engine_key = (engine_name or "").strip().lower()
    existing = conn.execute(
        "SELECT * FROM ocr_batches WHERE sha256 = ? AND engine = ?", (sha256, engine_key)
    ).fetchone()

    if existing is not None and not force:
        draft_rows = conn.execute(
            "SELECT id FROM ocr_drafts WHERE batch_id = ? ORDER BY region_index, id", (int(existing["id"]),)
        ).fetchall()
        return IntakeReport(
            batch_id=int(existing["id"]),
            source_image=existing["source_image"],
            sha256=sha256,
            engine=existing["engine"],
            segment_count=int(existing["segment_count"]),
            draft_ids=tuple(int(r["id"]) for r in draft_rows),
            skew_angle=float(existing["skew_angle"]),
            skipped_existing=True,
        )

    old_crop_paths: list[Path] = []
    if existing is not None and force:
        confirmed_count = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM ocr_drafts WHERE batch_id = ? AND status = 'confirmed'",
                (int(existing["id"]),),
            ).fetchone()["c"]
        )
        if confirmed_count:
            raise ValueError(
                f"该图片在引擎 {engine_key} 下已有 {confirmed_count} 条已确认的校对草稿（对应错题卡片已入库），"
                "为保留来源追溯不能强制重跑；请去掉 --force（幂等跳过），或更换图片后重新录入。"
            )
        old_rows = conn.execute(
            "SELECT crop_path FROM ocr_drafts WHERE batch_id = ?", (int(existing["id"]),)
        ).fetchall()
        old_crop_paths = [settings.home / row["crop_path"] for row in old_rows]

    engine = create_engine(engine_key)  # 未知引擎在此报错
    segmenter = segmenter or ProjectionSegmenter()
    rgb = load_image(path)
    if do_deskew:
        corrected, skew_angle = deskew(rgb)
    else:
        corrected, skew_angle = rgb.copy(), 0.0
    boxes: list[BBox] = segmenter.segment(corrected)

    # 每次处理使用独立随机短令牌，避免强制重跑时覆盖旧批次的裁切图（旧图失败时仍可预览，成功后统一清理）
    run_token = uuid4().hex[:8]
    created_crops: list[Path] = []
    crop_records: list[dict] = []
    try:
        for index, box in enumerate(boxes):
            crop = corrected.crop(box.as_tuple())
            crop_rel = Path("crops") / f"{sha256[:12]}_{run_token}_{index:02d}.png"
            crop_abs = settings.home / crop_rel
            crop.save(crop_abs, format="PNG")
            created_crops.append(crop_abs)
            result: OCRResult = engine.recognize(
                crop, OCRContext(region_index=index, source_path=path)
            )
            crop_records.append(
                {
                    "region_index": index,
                    "crop_path": crop_rel.as_posix(),
                    "bbox": box.as_list(),
                    "ocr_text": result.text,
                    "ocr_confidence": result.confidence,
                    "engine": result.engine or engine.name,
                }
            )

        now = created_at or utc_now()
        with conn:
            if existing is not None and force:
                conn.execute(
                    "DELETE FROM ocr_batches WHERE sha256 = ? AND engine = ?", (sha256, engine_key)
                )
            cursor = conn.execute(
                """
                INSERT INTO ocr_batches(class_id, source_image, sha256, engine, segment_count, skew_angle, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?)
                """,
                (int(class_id), str(path), sha256, engine_key, len(crop_records), float(skew_angle), now),
            )
            batch_id = int(cursor.lastrowid)
            draft_ids: list[int] = []
            for record in crop_records:
                draft_cursor = conn.execute(
                    """
                    INSERT INTO ocr_drafts(batch_id, region_index, source_image, crop_path, bbox, ocr_text,
                                           ocr_confidence, engine, status, created_at)
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                    """,
                    (
                        batch_id,
                        record["region_index"],
                        str(path),
                        record["crop_path"],
                        json.dumps(record["bbox"]),
                        record["ocr_text"],
                        record["ocr_confidence"],
                        record["engine"],
                        now,
                    ),
                )
                draft_ids.append(int(draft_cursor.lastrowid))
    except Exception:
        for crop_path in created_crops:
            crop_path.unlink(missing_ok=True)
        raise

    # 数据库提交成功后再清理旧批次裁切图（仅限数据目录内部，失败不影响本次结果）
    if old_crop_paths:
        home = settings.home.resolve()
        new_crop_paths = {crop.resolve() for crop in created_crops}
        for old_path in old_crop_paths:
            resolved = old_path.resolve()
            if resolved in new_crop_paths or (resolved != home and home not in resolved.parents):
                continue
            try:
                resolved.unlink(missing_ok=True)
            except OSError:
                pass

    return IntakeReport(
        batch_id=batch_id,
        source_image=str(path),
        sha256=sha256,
        engine=engine_key,
        segment_count=len(crop_records),
        draft_ids=tuple(draft_ids),
        skew_angle=float(skew_angle),
        skipped_existing=False,
    )


def resolve_crop_path(settings: Settings, crop_path: str) -> Path:
    """把草稿中保存的相对裁切图路径解析为绝对路径（限制在数据目录内）。"""
    candidate = (settings.home / crop_path).resolve()
    home = settings.home.resolve()
    if home != candidate and home not in candidate.parents:
        raise ValueError("非法的裁切图路径")
    return candidate


__all__ = ["IntakeReport", "OCREngineUnavailable", "file_sha256", "intake_scan", "resolve_crop_path"]
