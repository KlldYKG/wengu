"""图像预处理：灰度、Otsu 二值化与小角度倾斜矫正（纯 Pillow 实现）。

为什么不用 OpenCV：首版只需处理“手机/扫描仪拍平后的轻微倾斜 + 纸质背景”，
用 Pillow 的行投影方差即可在无原生依赖的情况下完成，方便乡村学校旧电脑安装。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

from .contracts import BBox  # noqa: F401  (re-export for callers)


@dataclass(frozen=True)
class PreprocessedPage:
    image: Image.Image
    skew_angle: float
    gray: Image.Image
    binary: Image.Image


def load_image(path_or_image: str | Path | Image.Image) -> Image.Image:
    if isinstance(path_or_image, Image.Image):
        return path_or_image.convert("RGB")
    path = Path(path_or_image)
    if not path.exists():
        raise FileNotFoundError(f"找不到图像文件：{path}")
    with Image.open(path) as image:
        return image.convert("RGB")


def to_gray(image: Image.Image) -> Image.Image:
    return image.convert("L") if image.mode != "L" else image.copy()


def otsu_threshold(gray: Image.Image) -> int:
    """Otsu 最大类间方差阈值（纯 Python 直方图实现）。"""
    histogram = gray.histogram()
    total = sum(histogram)
    if total == 0:
        return 128
    sum_all = sum(i * h for i, h in enumerate(histogram))
    sum_background = 0.0
    weight_background = 0
    best_variance = -1.0
    best_threshold = 128
    for threshold in range(256):
        weight_background += histogram[threshold]
        if weight_background == 0:
            continue
        weight_foreground = total - weight_background
        if weight_foreground == 0:
            break
        sum_background += threshold * histogram[threshold]
        mean_background = sum_background / weight_background
        mean_foreground = (sum_all - sum_background) / weight_foreground
        variance = weight_background * weight_foreground * (mean_background - mean_foreground) ** 2
        if variance > best_variance:
            best_variance = variance
            best_threshold = threshold
    return best_threshold


def binarize(gray: Image.Image, threshold: int | None = None) -> Image.Image:
    """返回二值图（L 模式）：墨迹为 0，纸张为 255。"""
    gray = gray if gray.mode == "L" else gray.convert("L")
    thr = otsu_threshold(gray) if threshold is None else int(threshold)
    return gray.point(lambda p: 255 if p > thr else 0, mode="L")


def estimate_skew(gray: Image.Image, max_angle: float = 4.0, step: float = 0.25) -> float:
    """估计需要施加的矫正旋转角（度，Pillow 约定：正值为逆时针）。

    原理：把页面二值化后按候选角度旋转，计算每一行墨迹像素数（行投影）；
    当文字行完全水平时，行投影的“峰谷差”最大（相邻行差值平方和最大）。
    在缩小图上搜索，兼顾速度与精度。
    """
    if max_angle <= 0 or step <= 0:
        return 0.0
    width, height = gray.size
    scale = min(1.0, 720.0 / max(width, 1))
    small_gray = gray.resize((max(1, int(width * scale)), max(1, int(height * scale))), Image.Resampling.BILINEAR)
    binary = binarize(small_gray)
    ink = ImageOps.invert(binary)  # 墨迹=255，背景=0

    steps = int(round(max_angle / step))
    candidates = [round(i * step, 4) for i in range(-steps, steps + 1)]
    # 先检查 0°，再按 |angle| 由小到大，避免同分时偏向大角度
    candidates.sort(key=lambda value: (abs(value), value))

    best_angle = 0.0
    best_score = _projection_sharpness(ink)
    for angle in candidates:
        if abs(angle) < 1e-9:
            continue
        rotated = ink.rotate(angle, resample=Image.Resampling.BILINEAR, expand=False, fillcolor=0)
        score = _projection_sharpness(rotated)
        if score > best_score * 1.0001:
            best_score = score
            best_angle = angle
    return float(best_angle)


def axis_projections(image: Image.Image) -> tuple[list[int], list[int]]:
    """返回 (列投影, 行投影)：每个 x 的墨迹像素数、每个 y 的墨迹像素数。

    输入应为墨迹掩膜图（L 模式，墨迹 255、背景 0）。用 Pillow 的 BOX 缩放求均值：
    像素值 = 255 × 墨迹占比，再乘以对应边长即可还原像素计数，纯 C 实现、速度很快。
    （不直接使用 getprojection：Pillow 不同版本对其返回值的语义不一致。）
    """
    gray = image.convert("L")
    width, height = gray.size
    if width == 0 or height == 0:
        return [], []
    column_image = gray.resize((width, 1), Image.Resampling.BOX)
    row_image = gray.resize((1, height), Image.Resampling.BOX)
    columns = [int(round(value * height / 255.0)) for value in column_image.tobytes()]
    rows = [int(round(value * width / 255.0)) for value in row_image.tobytes()]
    return columns, rows


def _projection_sharpness(ink: Image.Image) -> float:
    _, rows = axis_projections(ink)
    return float(sum((rows[i] - rows[i - 1]) ** 2 for i in range(1, len(rows))))


def deskew(image: Image.Image, max_angle: float = 4.0, step: float = 0.25) -> tuple[Image.Image, float]:
    """对图像做小角度倾斜矫正，返回 (矫正后图像, 施加的角度)。"""
    rgb = load_image(image)
    angle = estimate_skew(to_gray(rgb), max_angle=max_angle, step=step)
    if abs(angle) < 1e-9:
        return rgb.copy(), 0.0
    corrected = rgb.rotate(angle, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=(255, 255, 255))
    return corrected, angle


def preprocess(image: Image.Image, *, do_deskew: bool = True, max_angle: float = 4.0) -> PreprocessedPage:
    rgb = load_image(image)
    angle = 0.0
    if do_deskew:
        rgb, angle = deskew(rgb, max_angle=max_angle)
    gray = to_gray(rgb)
    binary = binarize(gray)
    return PreprocessedPage(image=rgb, skew_angle=angle, gray=gray, binary=binary)
