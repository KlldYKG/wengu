"""图像与 OCR 流水线契约（A 角色）。

上层代码只依赖本文件定义的 OCREngine / Segmenter 接口与 OCRResult 数据结构；
更换 OCR 引擎（Tesseract / PaddleOCR / 测试替身）不需要修改 intake、数据库或 Web 层。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from PIL import Image


class OCREngineUnavailable(RuntimeError):
    """OCR 引擎或其后端依赖不可用（未安装、缺少可执行文件、缺少 sidecar 初稿等）。"""


@dataclass(frozen=True)
class BBox:
    """像素坐标系下的矩形框：左上 (x0, y0)，右下 (x1, y1)，右下为开区间。"""

    x0: int
    y0: int
    x1: int
    y1: int

    def __post_init__(self) -> None:
        if self.x1 < self.x0 or self.y1 < self.y0:
            raise ValueError(f"非法矩形框：{self.as_list()}")

    @property
    def width(self) -> int:
        return self.x1 - self.x0

    @property
    def height(self) -> int:
        return self.y1 - self.y0

    @property
    def area(self) -> int:
        return self.width * self.height

    @property
    def center(self) -> tuple[float, float]:
        return ((self.x0 + self.x1) / 2.0, (self.y0 + self.y1) / 2.0)

    def as_list(self) -> list[int]:
        return [self.x0, self.y0, self.x1, self.y1]

    def as_tuple(self) -> tuple[int, int, int, int]:
        return (self.x0, self.y0, self.x1, self.y1)

    def iou(self, other: BBox) -> float:
        inter_x0 = max(self.x0, other.x0)
        inter_y0 = max(self.y0, other.y0)
        inter_x1 = min(self.x1, other.x1)
        inter_y1 = min(self.y1, other.y1)
        inter_w = max(0, inter_x1 - inter_x0)
        inter_h = max(0, inter_y1 - inter_y0)
        inter = inter_w * inter_h
        union = self.area + other.area - inter
        return float(inter / union) if union > 0 else 0.0

    @classmethod
    def from_list(cls, values: list[int] | tuple[int, ...]) -> BBox:
        if len(values) != 4:
            raise ValueError(f"bbox 需要 4 个整数，收到：{values!r}")
        return cls(*(int(v) for v in values))


@dataclass(frozen=True)
class OCRContext:
    """识别上下文：侧车（sidecar）演示引擎按 region_index 取初稿，真实引擎会忽略它。"""

    region_index: int
    source_path: Path | None = None


@dataclass(frozen=True)
class OCRResult:
    text: str
    confidence: float | None
    engine: str


class OCREngine(ABC):
    """OCR 引擎插件接口（契约之一）。"""

    name: str = "base"

    @abstractmethod
    def recognize(self, image: Image.Image, context: OCRContext | None = None) -> OCRResult:
        """识别单张题块裁切图，返回纯文本与可选置信度（0~1）。"""


class Segmenter(ABC):
    """切题器接口：把整页图像切成若干按阅读顺序排列的题块。"""

    name: str = "base"

    @abstractmethod
    def segment(self, image: Image.Image) -> list[BBox]:
        """输入整页图像（RGB），返回从上到下的题块矩形列表。"""
