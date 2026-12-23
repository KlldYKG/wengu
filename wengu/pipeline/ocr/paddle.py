"""PaddleOCR 适配器（真实 OCR 引擎实现之二，依赖可选包 paddleocr）。

注意：PaddleOCR 2.x 与 3.x 的返回结构不同，本适配器用宽容解析同时兼容两种常见形态：
- 2.x: [[ [box, (text, score)], ... ]]
- 3.x: [{"rec_texts": [...], "rec_scores": [...]}]
具体版本行为需在安装 PaddleOCR 的机器上按 docs/验收与验证记录.md 复测。
"""

from __future__ import annotations

from typing import Any

from PIL import Image

from ..contracts import OCRContext, OCREngine, OCREngineUnavailable, OCRResult


def _extract_lines(raw: Any) -> list[tuple[str, float | None]]:
    lines: list[tuple[str, float | None]] = []

    def collect(node: Any) -> None:
        if node is None:
            return
        if isinstance(node, dict):
            if "rec_texts" in node:
                texts = node.get("rec_texts") or []
                scores = node.get("rec_scores") or [None] * len(texts)
                for text, score in zip(texts, scores):
                    if str(text).strip():
                        lines.append((str(text), float(score) if isinstance(score, (int, float)) else None))
            else:
                for value in node.values():
                    collect(value)
            return
        if isinstance(node, (list, tuple)):
            # PaddleOCR 2.x 的单行结果：[box, (text, score)]
            if (
                len(node) == 2
                and isinstance(node[1], (list, tuple))
                and len(node[1]) == 2
                and isinstance(node[1][0], str)
                and isinstance(node[1][1], (int, float))
            ):
                text = node[1][0]
                if text.strip():
                    lines.append((text, float(node[1][1])))
                return
            if len(node) == 2 and isinstance(node[0], str) and isinstance(node[1], (int, float)):
                # 单独的 (text, score) 元素
                if node[0].strip():
                    lines.append((node[0], float(node[1])))
                return
            for item in node:
                collect(item)
            return
        if hasattr(node, "rec_texts"):
            texts = getattr(node, "rec_texts") or []
            scores = getattr(node, "rec_scores", None) or [None] * len(texts)
            for text, score in zip(texts, scores):
                if str(text).strip():
                    lines.append((str(text), float(score) if isinstance(score, (int, float)) else None))

    collect(raw)
    return lines


class PaddleOCREngine(OCREngine):
    name = "paddleocr"

    def __init__(self, lang: str = "ch") -> None:
        self.lang = lang
        self._ocr: Any = None

    def _load(self) -> None:
        try:
            from paddleocr import PaddleOCR
        except ImportError as exc:
            raise OCREngineUnavailable(
                "未安装 PaddleOCR 适配器依赖。请运行："
                'pip install "wengu[ocr-paddle]"（首次运行会自动下载模型，需要联网；模型缓存后可离线使用）。'
            ) from exc
        try:
            self._ocr = PaddleOCR(use_angle_cls=True, lang=self.lang, show_log=False)
        except TypeError:
            # PaddleOCR 3.x 移除了 use_angle_cls/show_log 参数
            self._ocr = PaddleOCR(lang=self.lang)

    def recognize(self, image: Image.Image, context: OCRContext | None = None) -> OCRResult:
        if self._ocr is None:
            self._load()
        try:
            import numpy as np
        except ImportError as exc:
            raise OCREngineUnavailable(
                "PaddleOCR 需要 numpy 支持，请安装 PaddleOCR 的完整依赖（pip install paddleocr 会自动安装）。"
            ) from exc
        array = np.asarray(image.convert("RGB"))[:, :, ::-1].copy()  # PaddleOCR 使用 BGR
        try:
            raw = self._ocr.ocr(array)
        except Exception as exc:  # pragma: no cover - 依赖外部模型
            raise OCREngineUnavailable(f"PaddleOCR 识别失败：{exc}") from exc

        lines = _extract_lines(raw)
        text = "\n".join(t for t, _ in lines).strip()
        scores = [score for _, score in lines if score is not None]
        confidence = round(sum(scores) / len(scores), 4) if scores else None
        return OCRResult(text=text, confidence=confidence, engine=self.name)
