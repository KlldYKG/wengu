"""侧车文本引擎（sidecar）：无 OCR 依赖环境下的演示/测试替身。

它不是 OCR：不读取图片内容，而是读取与源图同名的 ``<stem>.ocr.json``：
    {"regions": [{"index": 0, "text": "1. 计算：..."}, ...]}
按 region_index 返回“OCR 初稿”。用途：
1. 让无 Tesseract / PaddleOCR 的电脑也能跑通“扫描 → 切题 → 校对 → 组卷”全链路；
2. 在测试与语料指标流水线中验证切题与上层接口的可复现性。
真实使用必须换成 tesseract 或 paddleocr 引擎（见 README 与教师手册）。
"""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from ..contracts import OCRContext, OCREngine, OCREngineUnavailable, OCRResult


class SidecarTextEngine(OCREngine):
    name = "sidecar"

    def recognize(self, image: Image.Image, context: OCRContext | None = None) -> OCRResult:
        if context is None or context.source_path is None:
            raise OCREngineUnavailable("sidecar 引擎需要知道源图片路径（OCRContext.source_path）")
        sidecar_path = Path(context.source_path).with_suffix(".ocr.json")
        if not sidecar_path.exists():
            raise OCREngineUnavailable(
                f"未找到 sidecar 初稿文件：{sidecar_path}（sidecar 仅用于演示，真实 OCR 请使用 tesseract 或 paddleocr）"
            )
        data = json.loads(sidecar_path.read_text(encoding="utf-8"))
        for region in data.get("regions", []):
            if int(region.get("index", -1)) == int(context.region_index):
                return OCRResult(text=str(region.get("text", "")).strip(), confidence=None, engine=self.name)
        raise OCREngineUnavailable(
            f"sidecar 初稿 {sidecar_path.name} 中没有第 {context.region_index} 块（切题数量可能多于预期）"
        )
