"""OCR 引擎注册表（插件化契约的落点）。

上层只调用 ``create_engine(name)``；新增引擎只需实现 OCREngine 并 ``register_engine``，
无需修改 intake、数据库或 Web 代码。
"""

from __future__ import annotations

from collections.abc import Callable

from ..contracts import OCREngine, OCREngineUnavailable
from .paddle import PaddleOCREngine
from .sidecar import SidecarTextEngine
from .tesseract import TesseractEngine

ENGINE_FACTORIES: dict[str, Callable[[], OCREngine]] = {
    "tesseract": TesseractEngine,
    "paddleocr": PaddleOCREngine,
    "sidecar": SidecarTextEngine,
}

ENGINE_DESCRIPTIONS: dict[str, str] = {
    "tesseract": "Tesseract OCR（需安装 pytesseract 与系统 Tesseract 主程序及 chi_sim 语言包）",
    "paddleocr": "PaddleOCR（需安装 paddleocr，首次运行会下载模型）",
    "sidecar": "侧车文本引擎（非 OCR；仅用于无 OCR 环境演示与测试，读取同名 .ocr.json）",
}


def register_engine(name: str, factory: Callable[[], OCREngine], description: str = "") -> None:
    """注册/覆盖一个 OCR 引擎工厂（测试中可注册假引擎验证上层无需改动）。"""
    if not name or not callable(factory):
        raise ValueError("register_engine 需要非空的 name 与可调用的 factory")
    ENGINE_FACTORIES[name] = factory
    if description:
        ENGINE_DESCRIPTIONS[name] = description


def available_engines() -> list[str]:
    return sorted(ENGINE_FACTORIES)


def engine_help() -> str:
    return "\n".join(f"  - {name}: {ENGINE_DESCRIPTIONS.get(name, '')}" for name in available_engines())


def create_engine(name: str) -> OCREngine:
    key = (name or "").strip().lower()
    if key not in ENGINE_FACTORIES:
        raise ValueError(f"未知 OCR 引擎 {name!r}；可选引擎：{', '.join(available_engines())}")
    return ENGINE_FACTORIES[key]()


__all__ = [
    "ENGINE_DESCRIPTIONS",
    "ENGINE_FACTORIES",
    "OCREngine",
    "OCREngineUnavailable",
    "SidecarTextEngine",
    "TesseractEngine",
    "PaddleOCREngine",
    "available_engines",
    "create_engine",
    "engine_help",
    "register_engine",
]
