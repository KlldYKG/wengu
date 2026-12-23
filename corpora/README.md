# 语料库（corpora/）— 自造扫描样本与示例标签包

本目录是原方案 E 角色“语料库驱动质量”的落地：所有扫描样本、题目与标注均由项目自编，**不取自任何商业试卷、教辅或教材**，用于切题/OCR/倾斜矫正指标评估与端到端演示，规避内容版权风险。

## 1. 目录内容

| 路径 | 说明 |
|---|---|
| `label_pack.json` | 示例知识点标签包（初中数学/语文/英语，25 个节点）与错因四分法说明；`wengu init` 默认导入 |
| `build_corpora.py` | 生成脚本：用 Pillow 绘制 3 页“扫描件”（轻微倾斜 + 纸色底 + 少量噪点），同时输出标注与 sidecar 初稿 |
| `scans/sample_math_01.png` | 数学页：6 题，渲染倾斜 +1.6°，期望矫正 −1.6° |
| `scans/sample_chinese_01.png` | 语文页：5 题，渲染倾斜 −1.2°，期望矫正 +1.2° |
| `scans/sample_english_01.png` | 英语页：5 题，渲染倾斜 +0.9°，期望矫正 −0.9° |
| `scans/*.expected.json` | 真值标注：每题 `bbox`、`text`、`wrapped_lines`、`answer`、`knowledge_point`、`cause`、`difficulty`，以及页面倾斜信息与版权声明 |
| `scans/*.ocr.json` | **sidecar 演示引擎**的“模拟 OCR 初稿”（按题块顺序的文本）。它不是真实 OCR 结果 |

总计 3 页、16 题、524 个有效字符（去空白）。

## 2. 标注格式示例

```json
{
  "page": "sample_math_01.png",
  "subject": "数学",
  "copyright": "全部题目由温故项目自编，仅用于切题与 OCR 评估，不来自任何商业试卷或教材。",
  "render_width": 900,
  "render_height": 1273,
  "render_rotation_deg": 1.6,
  "expected_correction_deg": -1.6,
  "page_ocr_text": "……",
  "expected_questions": [
    {
      "no": "1",
      "bbox": [80, 112, 656, 158],
      "text": "1. 计算：(-3) + 7 - (-2) = ______。",
      "wrapped_lines": ["1. 计算：(-3) + 7 - (-2) = ______。"],
      "answer": "6",
      "knowledge_point": "数学/数与代数/有理数运算",
      "cause": "calculation",
      "difficulty": 2
    }
  ]
}
```

- `bbox` 是 900×1273 页面像素坐标 `[x0, y0, x1, y1]`，由生成脚本在绘制时按文本外框 + 8 px 内边距计算；
- `expected_correction_deg = −render_rotation_deg`（Pillow 正角度为逆时针）；
- `*.ocr.json` 中 `regions[i].text` 是换行后的题块文本（与 `.expected.json` 的 `text` 去空白后等价），供 `sidecar` 按 `region_index` 读取。

## 3. 重新生成样本

```bash
python corpora/build_corpora.py
```

- 需要本机有可用的中文字体（脚本按 Windows `simsun.ttc`/`Deng.ttf`/`msyh.ttc`、Linux Noto CJK/文泉驿、macOS PingFang 顺序探测），脚本会自动断言页面内容不超出一页。
- 生成使用固定随机种子（页面噪点可复现）；已生成的 PNG/JSON 已随仓库保存，测试不依赖运行时字体。
- 新增题目：在 `PAGES` 中追加 `questions`（`text/answer/knowledge_point/cause/difficulty`），运行脚本即可自动得到新的 `bbox`、`.expected.json` 与 `.ocr.json`。请保持**全部自编**，不要录入商业试卷题目。

## 4. 指标口径（`wengu/pipeline/metrics.py`）

```bash
python -m wengu eval-corpora --ocr sidecar --out output/corpora_metrics.json
# 真实 OCR（需先安装）：
# python -m wengu eval-corpora --ocr tesseract --out output/metrics_tesseract.json
# python -m wengu eval-corpora --ocr paddleocr --out output/metrics_paddle.json
```

| 指标 | 定义 | 默认阈值 |
|---|---|---:|
| 切题命中 | 标注框与预测框一对一贪心匹配，IoU ≥ 0.5 记为命中 | — |
| 切题 Precision / Recall / F1 | 命中数 / 预测数；命中数 / 标注数；调和平均 | F1 ≥ 0.90 |
| 平均 IoU | 命中对的 IoU 均值 | 仅记录 |
| 倾斜矫正误差 | 引擎施加角 − 期望矫正角（绝对值），取各页最大 | ≤ 0.75° |
| OCR 字符准确率 | 1 − 总编辑距离 / 总标注字符数（去空白后按字符计算，仅在命中题块上评估） | ≥ 0.90 |

输出 JSON 包含逐页明细（`pages[]`：每个命中对、识别文本、编辑距离、IoU、置信度）与汇总（`aggregate`）、阈值（`thresholds`）、逐项检查（`checks`）及总判定（`passed`），可直接作为 CI 产物。引擎不可用时 `ocr_available=false` 并写明 `ocr_error`，判定不通过（CLI 退出码 2）。

## 5. 重要声明

- **sidecar 指标不是 OCR 质量**：`--ocr sidecar` 时字符准确率必然为 1.0（返回的就是语料自带文本），它只验证“切题 → 裁切 → 引擎接口 → CER 计算”链路与可复现性。真实 OCR 质量必须使用 `tesseract` 或 `paddleocr` 在本语料或真实扫描件上实测。
- 当前样本是**合成扫描件**（干净排版 + 轻微倾斜 + 少量噪点），比真实手机拍照更规整；真实场景中的透视变形、阴影、手指遮挡、折痕、多栏排版不在首版范围内，需要扩充真实（且已获授权）的样本后再评估。
- 语料中的“学生答案/解析”仅用于演示示例数据，不保证覆盖任何特定教材或考试大纲。
