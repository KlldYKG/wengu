"""生成自造扫描题样本库（E 角色）。

所有题目均为项目自编的简单文字题，不取自任何商业试卷或教材（规避版权风险）。
每页生成：
  scans/<name>.png            “扫描件”：轻微倾斜 + 纸色底 + 少量噪点
  scans/<name>.expected.json  标注：每题文本、答案、知识点、错因、期望 bbox 与矫正角
  scans/<name>.ocr.json       sidecar 引擎使用的“模拟 OCR 初稿”（按题块顺序）

用法：python corpora/build_corpora.py
"""

from __future__ import annotations

import json
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

CORPORA_DIR = Path(__file__).resolve().parent
SCANS_DIR = CORPORA_DIR / "scans"

PAGE_WIDTH = 900
PAGE_HEIGHT = 1273
MARGIN_X = 88
TOP_Y = 118
FONT_SIZE = 32
LINE_STEP = 52
EXTRA_GAP = 74
BBOX_PAD = 8
PAPER_COLOR = (250, 249, 244)
INK_COLOR = (28, 28, 32)

FONT_CANDIDATES: list[tuple[str, int]] = [
    ("C:/Windows/Fonts/simsun.ttc", 0),
    ("C:/Windows/Fonts/Deng.ttf", 0),
    ("C:/Windows/Fonts/msyh.ttc", 0),
    ("/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc", 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
    ("/System/Library/Fonts/PingFang.ttc", 0),
]

PAGES: list[dict] = [
    {
        "filename": "sample_math_01.png",
        "subject": "数学",
        "rotation_deg": 1.6,
        "seed": 11,
        "questions": [
            {
                "text": "1. 计算：(-3) + 7 - (-2) = ______。",
                "answer": "6",
                "knowledge_point": "数学/数与代数/有理数运算",
                "cause": "calculation",
                "difficulty": 2,
            },
            {
                "text": "2. 某数的 3 倍减去 4 等于 11，设这个数为 x，请列出方程并求解。",
                "answer": "3x - 4 = 11，解得 x = 5。",
                "knowledge_point": "数学/数与代数/一元一次方程",
                "cause": "knowledge_gap",
                "difficulty": 3,
            },
            {
                "text": "3. 数轴上点 A 表示 -2，点 B 与点 A 相距 5 个单位长度，且点 B 在点 A 的右侧，则点 B 表示的数是 ______。",
                "answer": "3",
                "knowledge_point": "数学/数与代数/绝对值与数轴",
                "cause": "misread",
                "difficulty": 3,
            },
            {
                "text": "4. 解方程：2(x - 1) = x + 3。",
                "answer": "x = 5",
                "knowledge_point": "数学/数与代数/一元一次方程",
                "cause": "calculation",
                "difficulty": 2,
            },
            {
                "text": "5. 一个角的补角比它的余角大 ______ 度。",
                "answer": "90",
                "knowledge_point": "数学/图形与几何/角的计算",
                "cause": "knowledge_gap",
                "difficulty": 2,
            },
            {
                "text": "6. 先化简，再求值：3a + 2a - 5，其中 a = 2。",
                "answer": "5",
                "knowledge_point": "数学/数与代数/整式的加减",
                "cause": "calculation",
                "difficulty": 2,
            },
        ],
    },
    {
        "filename": "sample_chinese_01.png",
        "subject": "语文",
        "rotation_deg": -1.2,
        "seed": 12,
        "questions": [
            {
                "text": "1. 补写诗句：海内存知己，__________。",
                "answer": "天涯若比邻",
                "knowledge_point": "语文/古诗文/古诗文默写",
                "cause": "knowledge_gap",
                "difficulty": 2,
            },
            {
                "text": "2. 补写诗句：会当凌绝顶，__________。",
                "answer": "一览众山小",
                "knowledge_point": "语文/古诗文/古诗文默写",
                "cause": "knowledge_gap",
                "difficulty": 2,
            },
            {
                "text": "3. 修改病句：通过这次活动，使我明白了合作的重要性。",
                "answer": "删去“通过”或“使”，改为：这次活动使我明白了合作的重要性。",
                "knowledge_point": "语文/语言基础/病句修改",
                "cause": "expression",
                "difficulty": 3,
            },
            {
                "text": "4. 解释加点词：温故而知新，可以为师矣。其中“故”的意思是 ______。",
                "answer": "学过的知识（旧的知识）",
                "knowledge_point": "语文/古诗文/文言实词",
                "cause": "knowledge_gap",
                "difficulty": 2,
            },
            {
                "text": "5. 把下面的句子改为转述句：小明说：“今天下雨了。”",
                "answer": "小明说，今天下雨了。",
                "knowledge_point": "语文/语言基础/句式变换",
                "cause": "expression",
                "difficulty": 3,
            },
        ],
    },
    {
        "filename": "sample_english_01.png",
        "subject": "英语",
        "rotation_deg": 0.9,
        "seed": 13,
        "questions": [
            {
                "text": "1. 用所给词的适当形式填空：She ______ (go) to school by bike every day.",
                "answer": "goes",
                "knowledge_point": "英语/语法/一般现在时",
                "cause": "knowledge_gap",
                "difficulty": 2,
            },
            {
                "text": "2. 用所给词的适当形式填空：There are two ______ (box) on the desk.",
                "answer": "boxes",
                "knowledge_point": "英语/语法/名词单复数",
                "cause": "knowledge_gap",
                "difficulty": 2,
            },
            {
                "text": "3. 单项选择：My brother ______ his homework at home every evening. A. do  B. does  C. doing  D. did",
                "answer": "B",
                "knowledge_point": "英语/语法/一般现在时",
                "cause": "misread",
                "difficulty": 2,
            },
            {
                "text": "4. 翻译句子：我们每天七点上学。",
                "answer": "We go to school at seven every day.",
                "knowledge_point": "英语/写作/句子翻译",
                "cause": "expression",
                "difficulty": 3,
            },
            {
                "text": "5. 改错：He don't like apples. 请写出修改后的句子。",
                "answer": "He doesn't like apples.",
                "knowledge_point": "英语/语法/一般现在时",
                "cause": "knowledge_gap",
                "difficulty": 2,
            },
        ],
    },
]


def load_cjk_font(size: int) -> ImageFont.FreeTypeFont:
    for path, index in FONT_CANDIDATES:
        font_path = Path(path)
        if not font_path.exists():
            continue
        try:
            font = ImageFont.truetype(str(font_path), size=size, index=index)
        except OSError:
            continue
        bbox = font.getbbox("题")
        if bbox and bbox[2] > bbox[0] and bbox[3] > bbox[1]:
            return font
    raise RuntimeError(
        "未找到可用的中文字体。请安装常见中文字体（如宋体/Noto CJK），或修改 FONT_CANDIDATES。"
    )


def wrap_text(text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    """按宽度折行（中文逐字、英文尽量在空格处断行）。"""
    lines: list[str] = []
    current = ""
    for char in text:
        if font.getlength(current + char) <= max_width:
            current += char
            continue
        if not current:
            current = char
            continue
        # 英文尽量不拆单词：回退到最近空格
        if char.isascii() and char != " " and " " in current:
            break_at = current.rfind(" ")
            head, tail = current[:break_at], current[break_at + 1 :]
            if head:
                lines.append(head)
                current = tail + char
                continue
        lines.append(current)
        current = "" if char == " " else char
    if current:
        lines.append(current)
    return lines


def build_page(spec: dict, font: ImageFont.FreeTypeFont) -> None:
    rng = random.Random(spec["seed"])
    image = Image.new("RGB", (PAGE_WIDTH, PAGE_HEIGHT), PAPER_COLOR)
    draw = ImageDraw.Draw(image)
    x_left = MARGIN_X
    max_width = PAGE_WIDTH - 2 * MARGIN_X
    y = TOP_Y

    expected_questions: list[dict] = []
    sidecar_regions: list[dict] = []
    for index, question in enumerate(spec["questions"]):
        lines = wrap_text(question["text"], font, max_width)
        line_boxes = []
        for line in lines:
            draw.text((x_left, y), line, font=font, fill=INK_COLOR)
            line_boxes.append(draw.textbbox((x_left, y), line, font=font))
            y += LINE_STEP
        x0 = min(box[0] for box in line_boxes)
        y0 = min(box[1] for box in line_boxes)
        x1 = max(box[2] for box in line_boxes)
        y1 = max(box[3] for box in line_boxes)
        expected_bbox = [
            max(0, int(x0) - BBOX_PAD),
            max(0, int(y0) - BBOX_PAD),
            min(PAGE_WIDTH, int(x1) + BBOX_PAD),
            min(PAGE_HEIGHT, int(y1) + BBOX_PAD),
        ]
        expected_questions.append(
            {
                "no": str(index + 1),
                "bbox": expected_bbox,
                "text": question["text"],
                "wrapped_lines": lines,
                "answer": question["answer"],
                "knowledge_point": question["knowledge_point"],
                "cause": question["cause"],
                "difficulty": question["difficulty"],
            }
        )
        sidecar_regions.append({"index": index, "text": "\n".join(lines)})
        y += EXTRA_GAP

    if y - EXTRA_GAP > PAGE_HEIGHT - 60:
        raise ValueError(f"页面 {spec['filename']} 内容超出一页，请减少题目或调整版式参数")

    rotation = float(spec["rotation_deg"])
    image = image.rotate(rotation, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=PAPER_COLOR)

    # 模拟扫描噪点（少量小点；切题算法应能过滤）
    noise_draw = ImageDraw.Draw(image)
    for _ in range(80):
        nx = rng.randint(8, PAGE_WIDTH - 9)
        ny = rng.randint(8, PAGE_HEIGHT - 9)
        radius = rng.choice([1, 1, 1, 2])
        shade = rng.randint(130, 195)
        noise_draw.ellipse((nx - radius, ny - radius, nx + radius, ny + radius), fill=(shade, shade, shade))

    SCANS_DIR.mkdir(parents=True, exist_ok=True)
    image_path = SCANS_DIR / spec["filename"]
    image.save(image_path, format="PNG", optimize=True)

    expected = {
        "page": spec["filename"],
        "subject": spec["subject"],
        "copyright": "全部题目由温故项目自编，仅用于切题与 OCR 评估，不来自任何商业试卷或教材。",
        "render_width": PAGE_WIDTH,
        "render_height": PAGE_HEIGHT,
        "render_rotation_deg": rotation,
        "expected_correction_deg": -rotation,
        "page_ocr_text": "\n".join(q["text"] for q in spec["questions"]),
        "expected_questions": expected_questions,
    }
    image_path.with_suffix(".expected.json").write_text(
        json.dumps(expected, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    image_path.with_suffix(".ocr.json").write_text(
        json.dumps(
            {
                "note": "sidecar 引擎的模拟 OCR 初稿（按题块顺序），不是真实 OCR 结果",
                "page": spec["filename"],
                "regions": sidecar_regions,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"已生成 {image_path.name}: {len(expected_questions)} 题，倾斜 {rotation:+.1f}°")


def main() -> None:
    font = load_cjk_font(FONT_SIZE)
    for spec in PAGES:
        build_page(spec, font)
    print(f"语料库已输出到：{SCANS_DIR}")


if __name__ == "__main__":
    main()
