"""投影轮廓切题器（A 角色）。

算法（纯 Pillow，无 numpy/OpenCV）：
1. Otsu 二值化 → 行投影（每行墨迹像素数）→ 连续非空行组成“文本行带”；
2. 按行带高度中位数过滤噪点行；相邻行带间距 > line_gap_ratio × 中位行高 → 判为新题；
3. 每个题块在纵向范围内做列投影，得到左右边界并外扩 pad；
4. 同一页题目按纵坐标从上到下输出。

对“题内行距小、题间留白大”的印刷/扫描试卷效果稳定；题号识别、公式图表等更复杂场景
可通过实现 Segmenter 接口替换（见 docs/架构与契约.md）。
"""

from __future__ import annotations

from PIL import Image, ImageOps

from .contracts import BBox, Segmenter
from .preprocess import axis_projections, binarize, load_image, to_gray


class ProjectionSegmenter(Segmenter):
    name = "projection-v1"

    def __init__(
        self,
        *,
        line_gap_ratio: float = 0.95,
        min_line_ink_ratio: float = 0.015,
        min_region_ink_ratio: float = 0.004,
        pad_ratio: float = 0.25,
        threshold: int | None = None,
    ) -> None:
        self.line_gap_ratio = line_gap_ratio
        self.min_line_ink_ratio = min_line_ink_ratio
        self.min_region_ink_ratio = min_region_ink_ratio
        self.pad_ratio = pad_ratio
        self.threshold = threshold

    def segment(self, image: Image.Image) -> list[BBox]:
        rgb = load_image(image)
        gray = to_gray(rgb)
        width, height = gray.size
        if width == 0 or height == 0:
            return []
        binary = binarize(gray, self.threshold)
        ink = ImageOps.invert(binary)  # 墨迹=255，背景=0

        # 1. 行投影与原始行带
        _, row_projection = axis_projections(ink)
        min_row_ink = max(2, int(width * 0.0015))
        bands: list[tuple[int, int]] = []
        start: int | None = None
        for y, value in enumerate(row_projection + [0]):
            if value >= min_row_ink and start is None:
                start = y
            elif value < min_row_ink and start is not None:
                bands.append((start, y))
                start = None
        if not bands:
            return []

        # 合并同一文本行内被笔画间隙切开的极窄空隙
        merged: list[tuple[int, int]] = []
        for band_start, band_end in bands:
            if merged and band_start - merged[-1][1] <= 2:
                merged[-1] = (merged[-1][0], band_end)
            else:
                merged.append((band_start, band_end))

        # 2. 过滤噪点行（墨迹总量太少）
        line_bands: list[tuple[int, int, int]] = []
        for band_start, band_end in merged:
            ink_total = sum(row_projection[band_start:band_end])
            if ink_total >= max(25, int(width * self.min_line_ink_ratio)):
                line_bands.append((band_start, band_end, ink_total))
        if not line_bands:
            return []
        heights = sorted(band_end - band_start for band_start, band_end, _ in line_bands)
        median_height = max(1, heights[len(heights) // 2])
        line_bands = [
            band for band in line_bands if (band[1] - band[0]) >= max(2, int(median_height * 0.35))
        ] or line_bands

        # 3. 按题间空白把行带合并成题块
        gap_threshold = max(3.0, median_height * self.line_gap_ratio)
        grouped: list[tuple[int, int]] = []
        current_start, current_end = line_bands[0][0], line_bands[0][1]
        for band_start, band_end, _ in line_bands[1:]:
            if band_start - current_end > gap_threshold:
                grouped.append((current_start, current_end))
                current_start, current_end = band_start, band_end
            else:
                current_end = max(current_end, band_end)
        grouped.append((current_start, current_end))

        # 4. 列投影求左右边界并外扩
        pad = max(2, int(round(median_height * self.pad_ratio)))
        boxes: list[BBox] = []
        for top, bottom in grouped:
            column_projection, _ = axis_projections(ink.crop((0, top, width, bottom)))
            ink_columns = [x for x, value in enumerate(column_projection) if value > 0]
            if not ink_columns:
                continue
            x0, x1 = ink_columns[0], ink_columns[-1] + 1
            ink_total = sum(column_projection)
            bbox = BBox(
                max(0, x0 - pad),
                max(0, top - pad),
                min(width, x1 + pad),
                min(height, bottom + pad),
            )
            if bbox.width < width * 0.02 or bbox.height < 3:
                continue
            if ink_total < width * self.min_region_ink_ratio:
                continue
            boxes.append(bbox)
        boxes.sort(key=lambda box: (box.y0, box.x0))
        return boxes
