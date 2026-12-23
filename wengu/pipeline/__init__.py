"""图像与 OCR 流水线模块（A 角色）：契约、预处理、切题、OCR 插件、录入与指标。"""

from .contracts import BBox, OCRContext, OCREngine, OCREngineUnavailable, OCRResult, Segmenter
from .intake import IntakeReport, intake_scan
from .ocr import available_engines, create_engine, engine_help, register_engine
from .preprocess import deskew, load_image
from .segmenter import ProjectionSegmenter

__all__ = [
    "BBox",
    "IntakeReport",
    "OCREngine",
    "OCREngineUnavailable",
    "OCRContext",
    "OCRResult",
    "ProjectionSegmenter",
    "Segmenter",
    "available_engines",
    "create_engine",
    "deskew",
    "engine_help",
    "intake_scan",
    "load_image",
    "register_engine",
]
