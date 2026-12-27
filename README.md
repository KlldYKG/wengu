# 温故 WenGu

[![CI](https://github.com/KlldYKG/wengu/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/KlldYKG/wengu/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](pyproject.toml)

> 本地优先的错题循环复习与纸质组卷工具：**扫描录入 → 人工校对 → 间隔重复调度 → 每周 A4 复习卷 → 学情报告**。教师用一台电脑和一台打印机即可跑通闭环，学生全程纸质作答、不需要手机；全部数据保存在本机 SQLite，零网络外发。

本项目是《开源项目设计：温故（WenGu）—— 本地优先的错题循环复习与纸质组卷工具》五人团队方案的**可运行实现（v0.3.0）**，不是概念原型：核心流水线、数据模型、调度引擎、PDF 排版、学情报告、本地 Web 校对台、命令行入口、示例数据与自动化测试均已落地。

**仓库**：<https://github.com/KlldYKG/wengu> · **更新日志**：[CHANGELOG.md](CHANGELOG.md)

![本地校对台](docs/images/web_review.png)

| 共性错题复习卷（A4） | 班级学情报告（1 页） |
|---|---|
| ![共性错题复习卷第一页](docs/images/paper_common_p1.png) | ![班级学情报告](docs/images/report_class.png) |

## 文档导航

- [教师手册](docs/教师手册.md)：零技术术语的图文操作步骤、界面说明与常见问题
- [架构与契约](docs/架构与契约.md)：模块依赖、三大契约、数据流与失败语义
- [数据模型](docs/数据模型.md)：13 张表字段说明、不变量与统计口径
- [调度引擎的教育学依据](docs/调度引擎的教育学依据.md)：间隔重复、SM-2 原始算法与教学化改造参数
- [验收与验证记录](docs/验收与验证记录.md)：验收标准 ↔ 证据、测试与指标实测、审查与改进记录
- [更新日志](CHANGELOG.md)：版本变更与已知限制

## 当前状态（2026-12-27）

- 可运行：`python -m wengu demo` 一条命令跑通“扫描 → 切题 → 校对 → 组卷 → 报告”并生成 6 份 PDF 与指标文件（见 `output/demo/`）。
- v0.2.0 新增：入库后卡片编辑（Web 弹层 / `cards edit`）、撤销上次确认（Web 按钮 / `drafts undo`，已有复习或已组卷时拒绝）、一致性备份与恢复（`backup` / `restore`，覆盖前自动备份当前数据库）、班级数据导出（`export` CSV/JSON，CSV 带 BOM 可用 Excel 直接打开）。
- v0.2.1 改进：为 Tesseract / PaddleOCR 适配器补齐 10 项离线单测（假模块隔离，不依赖真实引擎），并修复 PaddleOCR 非内置数值分数、生成器结果、`predict()` 回退与初始化错误包装等问题；真实引擎精度仍未实测。
- v0.3.0 新增：批量录入对错可撤销（Web「撤销上次提交」/ `grade --undo-last` / `POST /api/reviews/undo-last`，批次快照保存在 `review_batches`，有后续复习/归档/状态变化时拒绝）、SQLite WAL + `busy_timeout=5000` 并发加固与备份单文件化；数据库由 12 张表增至 13 张（旧库打开时自动补表，无需迁移脚本）。
- 测试：**101 项 pytest 全部通过**（约 34~45 秒），覆盖调度仿真、100 题 PDF 版式回归、Web API 原子性与安全边界、卡片编辑与撤销确认、批量对错撤销（含快照校验）、备份/恢复/导出、SQLite WAL 并发与备份单文件、Tesseract / PaddleOCR 适配器离线单测、CLI 端到端；`ruff` 零告警；GitHub Actions CI 在 `windows-latest` × Python 3.10 / 3.13 上自动执行 lint、全量测试与 `demo` 冒烟。
- 已交付示例产物：`output/demo/DEMO_SUMMARY.md`、`output/demo/papers/*.pdf`、`output/demo/reports/report_class1_2026-12-25.pdf`（1 页）。
- 诚实声明：本机没有安装 Tesseract 与 PaddleOCR，因此**真实 OCR 精度未实测**；演示与测试中的识别率 100% 来自 `sidecar` 替身引擎（读取语料库自带的模拟初稿，仅验证切题与链路）。安装真实引擎后运行 `python -m wengu eval-corpora --ocr tesseract` 即可实测真实指标。

## 核心闭环（与原方案一致）

```
周一~周四  学生错题留在练习册（不改变习惯）
   │
周五      扫描/拍照 ──► 图像矫正与切题 ──► OCR 初稿 ──► 本地 Web 校对台（教师逐题确认，约 10 秒/题）
   │                                                        │
   │                                                        ▼
   │                                          错题卡片 + 错因 + 知识点标签（SQLite）
   │                                                        │
   ├──────── 一键组卷 ◄── SM-2 教学化调度引擎（到期队列 / 优先级 / 已掌握保护）
   │             │
   │             ├─► 班级共性错题卷 PDF（A4，作答留白，答案独立成页）
   │             └─► 个人差异卷 PDF（按学生个人错题）
   ▼
下周      学生纸质作答 ──► 教师收卷批量勾选“对 / 错” ──► 调度引擎更新每题下次复习日期
   │
每月      班级学情报告：按知识点统计错误分布（一页 A4，不给学生排名）
```

## 环境要求与安装

- Python 3.10 及以上（在 Windows 11 + Python 3.13 上验证；代码无平台特定依赖）。
- 依赖：`reportlab`（PDF 排版）、`Pillow`（图像处理）。Web 服务与数据库只用 Python 标准库。
- 可选：`pytesseract` + Tesseract-OCR（含 `chi_sim` 语言包）或 `paddleocr`，用于真实 OCR；开发测试可选 `pytest`、`pypdfium2`、`ruff`。

```bash
cd wengu
python -m pip install -r requirements.txt          # 仅运行
# 或安装为可编辑包，并带上测试依赖：
python -m pip install -e ".[dev]"
```

> 入口统一使用 `python -m wengu ...`（无需把 Python Scripts 目录加入 PATH）。若执行过 `pip install -e .` 且 Scripts 在 PATH 中，也可以直接用 `wengu ...`。

Windows 下还可双击 `run_demo.bat`（看演示）或 `start_wengu.bat`（启动本地校对台）。

## 快速开始

### 1）一键端到端演示（推荐先跑）

```bash
python -m wengu demo --out output/demo
```

脚本会创建一个全新演示库（`output/demo/wengu_demo_data/wengu.db`），写入 1 个示例班级、8 名化名学生、24 张自编错题卡片（含 4 周复习历史），再把 3 页自造扫描件切题入队（16 块）、模拟教师确认 4 题（余 12 题留给 Web 演示），最后生成：

- `output/demo/papers/`：6 份 PDF（1 份共性卷 + 5 份个人差异卷，另 3 名学生因没有个人错题被跳过）
- `output/demo/reports/report_class1_2026-12-25.pdf`（1 页）与 `.md`
- `output/demo/corpora_metrics.json`、`output/demo/simulation_summary.json`
- `output/demo/DEMO_SUMMARY.md`（中文汇总，含指标与启动 Web 的命令）

> 安全约束：`--out` 必须是**空目录**或**之前由 `wengu demo` 生成且带 `.wengu_demo_generated` 标记的目录**；若指向已有教师资料的非空目录，命令会拒绝执行并保留原文件，避免误删 `papers/`、`reports/` 等目录。需要重跑时直接再次执行同一命令即可（目录带标记才会被清理重建）。

### 2）打开本地校对台（用演示数据库）

```bash
python -m wengu --home output/demo/wengu_demo_data web --port 8765
```

浏览器打开 `http://127.0.0.1:8765`（服务默认只绑定 `127.0.0.1`，不加载任何外部资源）：

- **① 待校对录入**：左侧队列 → 题块预览 + OCR 初稿 → 核对题干、填写答案、选知识点/错因/归属（班级共性或个人）→ `Ctrl + Enter` 入库并自动跳下一题（`Alt + 1~4` 快速选错因）。
- **② 批量录入对错**：选择班级与复习日期 → 逐题点选“对 / 错”，或“本页全部标为答对” → 提交本批；页面会显示每张卡新的间隔、下次复习日与掌握度；如点错可点「撤销上次提交」整批恢复。

### 3）真实使用：从零建班级到出卷

```bash
# 初始化数据目录（默认 ./wengu_data）与示例知识点标签包
python -m wengu init

# 建班级、加学生（学生姓名建议使用化名；也可用 --label-pack 导入自定义标签包）
python -m wengu class create --name "七年级(3)班" --grade "七年级"
python -m wengu student add --class-id 1 --name "林小满" --no 01
python -m wengu student add --class-id 1 --name "周知远" --no 02

# 扫描页入库（真实 OCR 用 --ocr tesseract 或 --ocr paddleocr）
python -m wengu intake 扫描页.png --class-id 1 --ocr tesseract
# 没有 OCR 引擎时，可用自造样本体验链路（sidecar 只读取同名 .ocr.json 初稿）：
#   python -m wengu intake corpora/scans/sample_math_01.png --class-id 1 --ocr sidecar

# 打开本地校对台逐题确认（或命令行 drafts confirm）
python -m wengu web --port 8765

# 周五组卷（共性卷 + 每位有个人错题学生的个人卷）
python -m wengu paper weekly --class-id 1 --date 2026-12-25 --size 12

# 下周收卷后批量录入对错（可在 Web 上操作，也可用命令行）
python -m wengu grade --set "1=correct,2=incorrect,3=对" --date 2026-12-25
# 点错或选错日期？撤销最近一次批量录入（恢复卡片状态并删除该批复习记录）
python -m wengu grade --undo-last

# 查看到期队列、班级学情报告
python -m wengu queue --class-id 1 --date 2026-12-25
python -m wengu report class --class-id 1 --date 2026-12-25
```

入库后发现录错可以修正，刚确认的可以撤销（恢复为待校对并删除刚创建的卡片）：

```bash
# 修改卡片内容 / 难度 / 归属（不影响调度状态）；Web 的“编辑”按钮等价
python -m wengu cards edit --id 12 --stem "修正后的题干" --difficulty 4 --student 1
# 撤销最近一次确认（或指定草稿：drafts undo 12）
python -m wengu drafts undo
# 备份（默认写到 <数据目录>/backups）与恢复（覆盖前自动备份当前数据库）
python -m wengu backup
python -m wengu restore wengu_data/backups/wengu_backup_20261227-130000.db --force
# 导出班级数据（默认 CSV，带 BOM 便于 Excel 直接打开；也可 --format json）
python -m wengu export --class-id 1 --format csv
```

## 命令行速查

| 命令 | 作用 |
|---|---|
| `init [--demo] [--label-pack FILE]` | 初始化数据库与标签包（示例标签包见 `corpora/label_pack.json`，可导入自定义） |
| `class create/list`、`student add/list` | 班级与学生花名册 |
| `intake IMAGE... --class-id ID --ocr tesseract\|paddleocr\|sidecar [--no-deskew] [--force]` | 图像矫正 → 切题 → OCR 初稿 → 校对队列（同图同引擎幂等；`--force` 仅允许重跑尚无“已确认”草稿的旧批次） |
| `drafts list/confirm/reject/undo` | 校对队列的查看、确认入库（支持 `--point 路径`、`--student` 等）、忽略；`undo [DRAFT_ID]` 撤销已确认草稿（恢复待校对并删除刚创建的卡片，已有复习/组卷/归档时拒绝） |
| `cards list [--class-id] [--scope common\|personal] [--student-id] [--json]` | 查看错题卡片与调度摘要 |
| `cards edit --id N [--stem ...] [--answer ...] [--analysis ...] [--cause ...] [--difficulty 1-5] [--point ...] [--clear-points] [--student ID\|--common]` | 修改已入库卡片的内容、知识点或归属（不影响调度状态） |
| `queue --class-id ID --date YYYY-MM-DD [--common\|--student-id N]` | 到期队列（按优先级确定性排序，已掌握排最后） |
| `grade --set "1=correct,2=错" --date YYYY-MM-DD`、`grade --undo-last` | 批量录入对/错（单事务，任一条非法整批不生效）；`--undo-last` 撤销最近一次批量录入（删除该批复习记录并恢复卡片调度状态，有后续复习/归档/状态变化时拒绝） |
| `paper common\|personal\|weekly --class-id ID --date YYYY-MM-DD [--size N] [--out DIR]` | 组卷并输出 A4 PDF（`personal` 需 `--student-id`） |
| `report class --class-id ID --date YYYY-MM-DD [--start DATE] [--out DIR]` | 班级学情报告（一页 PDF + Markdown，不给学生排名） |
| `backup [--out DIR] [--name FILE]`、`restore FILE [--force]`、`export --class-id ID [--format json\|csv] [--out DIR]` | 一致性备份（备份 API + 完整性校验）/ 恢复（校验备份、覆盖前自动备份当前数据库）/ 导出班级卡片与复习记录 |
| `web [--port 8765] [--host 127.0.0.1] [--no-browser]` | 本地校对与批量录入 Web 界面（非回环地址默认拒绝绑定） |
| `eval-corpora [--corpora DIR] [--ocr sidecar\|tesseract\|paddleocr] [--out FILE]` | 语料库切题/识别/矫正指标评估（可接 CI） |
| `simulate [--weeks 16] [--out FILE]` | 一学期调度仿真，验证三条调度性质 |
| `seed-demo`、`demo` | 写入示例数据 / 一键端到端演示 |

全局选项（写在子命令之前）：`--home DIR`（数据目录，默认 `./wengu_data`）、`--db FILE`、`--font FILE`；也可用环境变量 `WENGU_HOME`、`WENGU_DB`、`WENGU_FONT`。路径逻辑见 `wengu/config.py`。

## 目录结构（对应原方案五人分工）

```
wengu/
├── pyproject.toml / requirements.txt / LICENSE / README.md / CHANGELOG.md
├── .github/workflows/ci.yml             GitHub Actions：ruff + 101 项 pytest + demo 冒烟
├── run_demo.bat / start_wengu.bat       Windows 双击入口
├── wengu/
│   ├── __main__.py / cli.py             统一入口（python -m wengu）
│   ├── config.py / models.py / db.py / schema.sql / demo.py
│   ├── maintenance.py                   数据库一致性备份/恢复与班级数据 JSON/CSV 导出
│   ├── pipeline/                        A：图像与 OCR
│   │   ├── contracts.py                 OCREngine / Segmenter 接口、BBox、OCRResult
│   │   ├── preprocess.py                Otsu 二值化、行投影方差倾斜矫正（纯 Pillow）
│   │   ├── segmenter.py                 ProjectionSegmenter 投影轮廓切题
│   │   ├── ocr/                         插件注册表 + Tesseract / PaddleOCR / Sidecar 适配器
│   │   ├── intake.py                    intake_scan：预处理→切题→OCR→裁切图→草稿入队
│   │   └── metrics.py                   切题命中率（IoU≥0.5）、CER、倾斜误差评估
│   ├── cards/                           B：数据与标签
│   │   ├── tags.py                      层级知识点树、标签包导入、错因四分法
│   │   ├── repository.py                班级/学生/卡片/校对队列/试卷记录仓储
│   │   └── service.py                   confirm_draft / reject_draft / undo_confirm_draft 原子服务
│   ├── scheduler/                       C：记忆调度
│   │   ├── sm2.py                       SM-2 教学化改造（纯函数、确定性）
│   │   ├── service.py                   grade_batch / undo_last_grade_batch / due_queue / compute_priority
│   │   └── simulation.py                16 周学期仿真与性质检查
│   ├── print/                           D：组卷与排版
│   │   ├── layout.py                    共性卷/个人卷选卡策略（确定性）
│   │   ├── fonts.py                     中文字体探测与 CID 回退
│   │   ├── paper.py                     A4 PDF（作答留白、答案独立成页、页码页脚）
│   │   └── service.py                   生成并登记试卷；weekly pack
│   ├── reports/knowledge.py             极简学情报告（PDF + Markdown，无学生排名）
│   └── web/                             本地校对台（标准库 http.server + 零依赖前端）
│       ├── server.py                    仅回环地址、静态资源与 JSON API
│       └── static/{index.html,app.js,style.css}
├── corpora/                             E：自造样本库与标签包
│   ├── label_pack.json                  示例知识点标签包（25 个节点）
│   ├── build_corpora.py                 生成 3 页自造扫描件 + 标注 + sidecar 初稿
│   └── scans/                           900×1273 PNG、*.expected.json、*.ocr.json
├── tests/                               13 个测试文件、101 项测试（约 3900 行）
├── docs/
│   ├── 架构与契约.md                    模块依赖、三大契约、数据流与失败语义
│   ├── 数据模型.md                      13 张表、字段说明、统计口径
│   ├── 调度引擎的教育学依据.md           间隔重复、SM-2 原始算法与教学化改造参数
│   ├── 教师手册.md                      零技术术语图文操作手册
│   ├── 验收与验证记录.md                 方案验收标准 ↔ 证据、测试与指标实测
│   ├── 原始方案_温故WenGu.md             五人团队原方案（实现依据，原件副本）
│   └── images/                          真实界面与 PDF 渲染截图
└── output/demo/                         端到端演示产物（可重新生成；默认不入库）
```

## 首版实现范围与边界

**已实现（与原方案第 3 节逐项对应）**

1. **半自动错题录入**：小角度倾斜矫正 → 投影切题 → OCR 引擎插件（Tesseract / PaddleOCR 两个真实适配器 + Sidecar 演示替身）→ 待校对草稿队列 → Web/CLI 人工校对确认；失败整体回滚，切图不残留。
2. **错题卡片**：题干、答案、解析、知识点（层级树、多对多、主知识点）、错因四分法、难度 1~5、掌握度、班级共性/个人归属、来源草稿追溯；入库后可编辑内容/知识点/归属（Web 弹层与 `cards edit`，不影响调度状态），刚确认的可撤销（`drafts undo` 或 Web「撤销上次确认」，已有复习记录或已用于组卷时拒绝）。
3. **间隔重复调度引擎**：SM-2 教学化改造（二分对错映射质量分、1→3 天起步、42 天上限、连续 4 次答对视为已掌握且间隔至少 28 天、连续答错 EF 单调下降）、批量对错录入原子事务与**撤销上次提交**（`review_batches` 快照，仅最新一批且无后续复习/归档/状态变化时可撤销）、到期队列与优先级、16 周确定性仿真。
4. **每周组卷打印**：共性卷、个人差异卷、一键 `weekly`；A4 版式、题干自动换行、作答留白随行数增加并封顶、答案另起一页且题号一一对应、中文字体自动探测与回退；已掌握卡每卷最多占 1/5 且不用于凑数。
5. **极简学情报告**：按主知识点统计错题数/占比/复习错误率/主要错因 + 错因分布 + 教学建议，一页 A4 PDF 与 Markdown，含“未标注知识点”兜底、>12 个知识点自动合并为“其他”，**不含任何学生排名或个人成绩**。
6. **工程化与数据维护**：示例标签包、自造扫描语料与标注、指标流水线、测试套件、教师手册、架构契约与数据模型文档、一键演示与双击脚本；数据库一致性备份/恢复与班级数据 JSON / CSV（UTF-8 BOM）导出。

**首版明确不做（与原方案一致）**

不做自动批改（尤其主观题）；不做手写体自动擦除；不做复杂数学公式/几何图 OCR（首版聚焦文字题与简单算式，公式可手动补录）；不做学生间排名与对比；不做手机 App 与云平台。

**实现中声明的简化与已知限制**

- **共性卡的调度粒度**：一张卡片一条 `schedules` 记录。班级共性卡以班级整体录入对/错（一个班级一条状态），个人卡按学生录入；暂不支持“同一道共性题按学生分别追踪掌握度”。数据模型已为将来增加按学生分叉留出空间（`cards.student_id` 可空）。
- **OCR 真实精度未实测**：Tesseract 适配器依赖 `pytesseract` 与系统主程序，PaddleOCR 适配器兼容 2.x/3.x 常见返回结构但未在安装环境中验证；两者不可用时均抛出带安装指引的 `OCREngineUnavailable`。`sidecar` 不是 OCR。
- **扫描输入假设**：适用于较平整纸面的轻微倾斜（±4°）、单栏文字题、题间留白大于题内行距；不做透视矫正、去阴影/手指、多栏分栏、表格与图形识别。复杂版面可通过实现 `Segmenter` 接口替换。
- **知识点校对界面**一次选一个主知识点（数据层支持多知识点，CLI `--point` 可重复指定）。
- **花名册/标签管理**通过 CLI 与标签包 JSON 完成，未做独立的后台管理页面。
- **仿真不是真实学生实验**：`simulate` 用固定规则验证调度性质；真实教学效果仍需按原方案做 4 周以上试点。

## 关键设计决策

- **本地优先与隐私**：唯一持久化是本地 SQLite 文件（默认 `./wengu_data/wengu.db`）；Web 仅绑定回环地址，静态资源全部本地内联，无 CDN、无遥测；`WENGU_WEB_ALLOW_REMOTE=1` 才能绑定非回环地址。Web 层额外校验回环 `Host` 头（防 DNS Rebinding）、写接口强制 `Content-Type: application/json`（防跨站表单伪造）、下发 CSP 与 `nosniff` 响应头、500 错误不暴露内部细节；原方案中的“学生数据不出学校电脑”在实现层可审计。
- **契约先行、引擎可插拔**：`wengu/pipeline/contracts.py`（OCR 插件与切题器接口）、`wengu/schema.sql` + `models.py`（卡片数据 Schema）、`scheduler/service.py`（到期队列 API）构成三大契约；`register_engine()` 可注入自定义 OCR，`intake_scan` 与上层无需改动（测试已覆盖）。
- **确定性优先**：调度与选卡不读系统时间、不用随机数；所有业务日期（录入/复习/组卷/查看）均由参数传入；相同输入必然得到相同间隔、顺序与仿真摘要。
- **原子性与数据安全**：`confirm_draft`（建卡 + 更新草稿）、`grade_batch`（50 题批量录入）、`intake_scan` 的 OCR 失败清理均有测试覆盖；`--force` 重跑不会删除已确认草稿及其来源追溯，裁切图使用随机短令牌避免覆盖；`wengu demo` 只清理自己拥有的输出目录。列表/队列/报告接口已消除 N+1 查询（知识卡片、调度状态批量加载，到期筛选与按日过滤下推到 SQL）。
- **误提交可撤销**：每次批量对错提交在同一事务保存 `review_batches` 快照（每张卡的 `review_id` 与提交前/后调度、掌握度）；「撤销上次提交」在一个事务内删除该批 `reviews` 并恢复 `schedules` 与 `cards.mastery`。只允许撤销最新且未撤销的一批；若卡片已有更新复习记录、已归档、记录缺失或状态与提交时不一致则拒绝并保持原状。示例数据的历史复习（`track_batch=False`）不产生可撤销批次。
- **可修正与可回退**：校对入库后可随时编辑题干、答案、解析、错因、难度、知识点与归属（`POST /api/cards/{id}/update` / Web 编辑弹层 / `cards edit`），编辑不改动调度状态；刚确认的草稿可撤销（草稿回到待校对、卡片删除），但卡片已有复习记录、已用于组卷或已归档时拒绝撤销，保护历史与统计口径。
- **原子性与数据安全（批量撤销）**：`grade_batch` 任一条目非法整批回滚且不产生批次快照；`undo_last_grade_batch` 先整体校验再统一恢复，任何校验失败不产生半成品。
- **数据可备份、可带走**：`backup` 使用 SQLite 官方 backup API（而非直接复制文件）生成一致性快照并做 `PRAGMA integrity_check`，备份/恢复产物规范为单文件（DELETE 日志模式，无 `-wal`/`-shm` 伴随文件），可独立移动或只读打开；`restore` 校验备份有效性与必需表结构、覆盖已有数据库前自动再备份一份当前数据；`export` 导出 JSON 或 CSV（带 UTF-8 BOM，Excel 直接打开不乱码），数据不被锁定在本工具内。
- **本地并发健壮**：SQLite 连接默认启用外键、`busy_timeout=5000` 与 WAL（`synchronous` 保持 FULL）；Web 多标签页同时读/短写时读者不被写事务阻塞，写冲突等待而非立即报 `database is locked`；`backup` 能捕获尚未 checkpoint 的 WAL 提交。
- **语料库驱动质量**：`corpora/` 全部题目自编（规避试卷版权），每页含标注与预期矫正角；`eval-corpora` 输出逐页与汇总 JSON，指标口径与阈值写在 `wengu/pipeline/metrics.py`。

## 配置与参数

- 调度参数全部集中在 `wengu/config.py` 的 `SchedulerConfig`：`initial_ef=2.5`、`min_ef=1.3`、`max_ef=2.8`、`first_interval=1`、`second_interval=3`、`lapse_interval=1`、`max_interval=42`、`mastered_streak=4`、`mastered_interval=28`、`quality_correct=4`、`quality_incorrect=2`。
- 版式参数在 `PaperStyle`（A4、页边距 18/17/17 mm、题干 11.5 pt / 行距 18 pt、作答留白 34~68 mm、默认题量 12）。
- 字体：`--font` / `WENGU_FONT` 优先；否则自动探测系统宋体/黑体（Windows `simsun.ttc`/`simhei.ttf`、macOS Songti、Linux Noto/文泉驿），全部缺失时回退 ReportLab 内置 CID 字体 `STSong-Light`。

## 验证

```bash
python -m pytest                    # 101 passed
python -m ruff check wengu tests corpora
python -m wengu demo --out output/demo
python -m wengu eval-corpora --ocr sidecar --out output/demo/corpora_metrics.json
python -m wengu simulate --out output/demo/simulation_summary.json
```

当前实测摘要（详见 `docs/验收与验证记录.md`）：

- **101 项测试全部通过**：SM-2 纯函数、调度服务与原子性、16 周仿真、切题/OCR 插件、**批量对错撤销（恢复提交前调度/掌握度、重复撤销拒绝、后续复习/手工改状态/归档/记录缺失保护、示例数据历史不产生批次、Web/CLI/API 全链路）**、**SQLite WAL 连接配置与并发写/读快照、未 checkpoint 备份、备份单文件可移动只读打开、恢复后重新启用 WAL**、**Tesseract 与 PaddleOCR 适配器离线单测（假模块隔离 pytesseract / paddleocr / numpy，覆盖 2.x/3.x 返回结构、数值分数转换、生成器与 predict 回退、缺依赖/缺二进制/初始化失败等错误路径）**、录入幂等/失败回滚/强制重跑保护与裁切图清理、指标函数、选卡策略、100 题 PDF 版式（逐字符边界、题号/答案一一对应、答案独立起页）、学情报告一页与无排名、Web API 原子性与安全边界（Host / Content-Type / CSP / 通用 500）、查询次数有界回归、卡片编辑与归属校验、撤销确认（禁止撤销有复习/组卷/归档的卡片）及浏览器端恢复流程、一致性备份与恢复（含覆盖前自动备份与非法备份保护）、JSON/CSV 导出（BOM、字段与内容校验）、CLI 子命令与真实子进程入口（含 `grade --undo-last`）、示例数据、演示目录保护与演示产物。
- **语料库（sidecar）**：3 页 / 16 题块，切题 P=R=F1=1.0，平均 IoU 0.9192，倾斜矫正最大误差 0.15°；OCR 字符准确率 1.0（**模拟初稿，非真实 OCR**）。
- **学期仿真（16 周 × 5 种答题模式 × 8 卡 = 481 次复习事件）**：间隔全部落在 1~42 天；236 次“连续答错”检查中间隔与 EF 均未放大；已掌握事件间隔均 ≥28 天；始终答对组平均复习 6.0 次/卡，显著少于始终答错组的 16.0 次/卡；摘要 `e34a5c2f613f1a8f…`（可复现）。

## 继续迭代建议

1. 在装有 Tesseract/PaddleOCR 的机器上跑 `eval-corpora`，用真实扫描件扩充 `corpora/` 并记录两种引擎的实测 CER，再决定默认引擎。
2. 增加按学生分叉的共性卡掌握度（`card_student_states` 表与“个人卷纳入班级共性卡”策略）。
3. 校对台增加“批量确认相似题/快捷键全流程”，并用真实教师计时验证“≤10 秒/题”。
4. 打印适配：支持双面打印与答题卡样式、低龄学段更大字号主题；当前 PDF 已可直接普通打印。
5. 试点与反馈：按原方案联系 1 个班级试用 4 周，把教师反馈纳入选卡策略与报告口径。

## 许可与版权

- 代码与文档采用 [MIT License](LICENSE)。
- `corpora/` 中全部题目与扫描样张均由本项目自编，仅用于切题与 OCR 评估，不取自任何商业试卷或教材；示例学生姓名均为化名。真实使用中请遵守所在学校的学生信息与未成年人数据保护要求。
