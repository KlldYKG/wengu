"""中文字体发现与注册（跨平台回退到 ReportLab 内置 CID 字体 STSong-Light）。

优先级：显式 font_path / 环境变量 WENGU_FONT > 各系统中文字体 > STSong-Light。
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont

BODY_FONT_NAME = "WenGuSong"
BOLD_FONT_NAME = "WenGuHei"
CID_FONT_NAME = "STSong-Light"

_CACHE: FontSet | None = None


@dataclass(frozen=True)
class FontSet:
    regular: str
    bold: str
    source: str


def _body_candidates() -> list[tuple[str, int]]:
    if sys.platform.startswith("win"):
        return [
            ("C:/Windows/Fonts/simsun.ttc", 0),
            ("C:/Windows/Fonts/Deng.ttf", 0),
            ("C:/Windows/Fonts/msyh.ttc", 0),
        ]
    if sys.platform == "darwin":
        return [
            ("/System/Library/Fonts/Supplemental/Songti.ttc", 0),
            ("/System/Library/Fonts/STHeiti Light.ttc", 0),
        ]
    return [
        ("/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc", 0),
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
        ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
        ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", 0),
    ]


def _bold_candidates() -> list[tuple[str, int]]:
    if sys.platform.startswith("win"):
        return [
            ("C:/Windows/Fonts/simhei.ttf", 0),
            ("C:/Windows/Fonts/msyhbd.ttc", 0),
        ]
    if sys.platform == "darwin":
        return [
            ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
            ("/System/Library/Fonts/Supplemental/Songti.ttc", 0),
        ]
    return [
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 0),
        ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
    ]


def _try_register(name: str, path: str | os.PathLike[str], subfont_index: int = 0) -> bool:
    font_path = Path(path).expanduser()
    if not font_path.exists():
        return False
    if name in pdfmetrics.getRegisteredFontNames():
        return True
    try:
        pdfmetrics.registerFont(TTFont(name, str(font_path), subfontIndex=subfont_index))
        return True
    except Exception:
        return False


def register_fonts(font_path: str | os.PathLike[str] | None = None) -> FontSet:
    """注册并返回可用字体集合。结果按进程缓存；传入显式 font_path 时会重新解析。"""
    global _CACHE
    explicit = font_path or os.environ.get("WENGU_FONT")
    if _CACHE is not None and not explicit:
        return _CACHE

    regular_name: str | None = None
    bold_name: str | None = None
    source = ""

    body_candidates: list[tuple[str, int]] = []
    if explicit:
        body_candidates.append((str(Path(explicit).expanduser()), 0))
    body_candidates.extend(_body_candidates())
    for path, index in body_candidates:
        if _try_register(BODY_FONT_NAME, path, index):
            regular_name = BODY_FONT_NAME
            source = str(Path(path).expanduser())
            break

    if regular_name is not None:
        for path, index in _bold_candidates():
            if _try_register(BOLD_FONT_NAME, path, index):
                bold_name = BOLD_FONT_NAME
                break

    if regular_name is None:
        # 回退：ReportLab 内置中文 CID 字体，不嵌入字体文件；现代 PDF 阅读器均可显示
        if CID_FONT_NAME not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(UnicodeCIDFont(CID_FONT_NAME))
        regular_name = CID_FONT_NAME
        bold_name = CID_FONT_NAME
        source = "STSong-Light (ReportLab CID 内置字体)"

    _CACHE = FontSet(regular=regular_name, bold=bold_name or regular_name, source=source)
    return _CACHE
