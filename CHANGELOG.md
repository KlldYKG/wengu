# 更新日志

本项目当前处于 `0.x` 开发期，公开接口与行为可能随迭代调整；所有显著变更记录在此文件中。

## [v0.3.0] - 2026-12-27

### 新增功能（撤销批量录入对错提交）

- 新增 `review_batches` 表（第 13 张表；旧库打开时由 `init_db` 自动补建，不修改既有表结构）：每次 `grade_batch` 提交在同一事务内记录该批每张卡的 `review_id`、提交前/后的调度状态与掌握度快照；示例数据的历史复习通过 `track_batch=False` 不产生可撤销批次。
- 新增“撤销上次提交”：CLI `grade --undo-last`、API `POST /api/reviews/undo-last`、Web「批量录入对错」工具栏 **撤销上次提交** 按钮；`POST /api/reviews/batch` 返回 `batch_id` 与 `ok/outcomes` 兼容，`GET /api/meta` 的 `stats.last_review_batch` 提供最近批次信息。撤销在单事务中删除该批 `reviews` 并恢复 `schedules` 与 `cards.mastery`。
- 保护规则：仅允许撤销“最新一批且尚未撤销”的提交；若期间卡片已有更新复习记录、已归档、复习记录缺失或调度状态与提交时不一致，拒绝撤销并保持全部数据不变；单条 `record_review` 不计入可撤销批次。

### 改进（SQLite 并发与备份自包含）

- 数据库连接默认启用 **WAL（Write-Ahead Logging）+ `busy_timeout=5000`**（外键约束与 `synchronous=FULL` 保持不变）：Web 多标签页同时读/短写时读者不被写事务阻塞，写冲突最多等待 5 秒而非立即报 `database is locked`。
- `backup` / `restore` 完成写入后将目标数据库规范化为**单文件**（`PRAGMA journal_mode=DELETE`，合并/清理 WAL）：备份产物无 `-wal`/`-shm` 伴随文件，可单独移动或以只读方式打开；空闲数据库保持单文件，下一次 `connect()` 自动重新启用 WAL。备份包含 WAL 中尚未 checkpoint 的已提交数据。

### 测试

- 新增 `tests/test_db.py`（3 项）：连接 PRAGMA（WAL / busy_timeout / 外键 / synchronous）；读者持有快照事务时写者仍可提交；未 checkpoint 的 WAL 提交被备份捕获、备份移动后只读完整可读、从备份恢复覆盖 WAL 数据库后空闲单文件且重连回到 WAL。
- 新增/扩充批量撤销测试（服务层 3 项、Web API 1 项、CLI 1 项）：恢复提交前调度与掌握度、重复撤销拒绝、后续复习/手工改状态/归档/记录缺失保护、示例历史不产生批次、`grade --undo-last` 与按钮/API 全链路；调整 `tests/test_web.py` 通用 500 用例为删除数据表。
- 测试总数 93 → **101 项**；README、`docs/架构与契约.md`、`docs/数据模型.md`、`docs/教师手册.md`、`docs/验收与验证记录.md` 同步更新。

## [v0.2.1] - 2026-12-27

### 改进与修复（OCR 适配器）

- **PaddleOCR 适配器健壮性**：
  - `_extract_lines` 兼容非内置数值类型的置信度（如 `numpy.float32` 等可转 `float` 的数值），避免 2.x/3.x 分数因 `isinstance(..., (int, float))` 判断失败而丢失；布尔、字符串等非法分数按“无置信度”处理但保留文本。
  - 支持返回生成器等一次性可迭代对象的 OCR 结果（如 3.x `predict()`），并补充 `ocr()` 缺失时回退调用 `predict()`；实例两者都没有时抛出清晰的 `OCREngineUnavailable`。
  - PaddleOCR 初始化失败（如模型下载/运行库问题）统一包装为 `OCREngineUnavailable`（含“初始化失败”提示），不再向 CLI 抛出原始堆栈。
- **Tesseract 适配器**：未改实现，补充离线单测锁定现有行为（语言参数、RGB 转换、空白/负分/非数字置信度、缺主程序/缺 `chi_sim`/非预期异常透传）。

### 测试与文档

- 新增 `tests/test_ocr_adapters.py`（10 项）：通过注入假的 `pytesseract` / `paddleocr` / `numpy` 模块覆盖两个真实适配器的解析、置信度与错误分支，**不需要安装真实 OCR 引擎**，也不新增任何运行或测试依赖。
- 测试总数 83 → **93 项**，`ruff` 零告警；README、`docs/架构与契约.md`、`docs/验收与验证记录.md` 同步更新。
- 真实 Tesseract / PaddleOCR 精度仍**未实测**（本机未安装），安装后运行 `python -m wengu eval-corpora --ocr tesseract` / `--ocr paddleocr` 并按记录复核。

## [v0.2.0] - 2026-12-27

### 新增功能

- **卡片编辑**：入库后可修改题干、答案、解析、错因、难度、知识点（替换或清空）与归属（班级共性 ↔ 学生，校验学生必须属于同一班级）。入口：`cards edit --id N [...]`、`POST /api/cards/{id}/update`、Web「批量录入对错」表格每行的「编辑」弹层。编辑**不影响调度状态**（下次复习日、掌握度、复习记录均不变）。
- **撤销确认**：`drafts undo [DRAFT_ID]`、`POST /api/drafts/{id}/undo`、`POST /api/drafts/undo-last`、Web「撤销上次确认」按钮。单事务内把草稿恢复为 `pending` 并删除刚创建的卡片；卡片已有复习记录、已用于组卷或已归档时拒绝撤销（保护历史与统计口径）。`/api/meta` 统计新增 `last_confirmed` 供前端显示按钮可用状态。
- **数据维护**：
  - `backup [--out DIR] [--name FILE]`：使用 SQLite 官方 backup API 生成一致性快照，并执行 `PRAGMA integrity_check`；默认输出到 `<home>/backups/wengu_backup_<时间戳>.db`。
  - `restore FILE [--force]`：校验备份为有效 SQLite、包含必需数据表且完整性通过；目标数据库已有数据时必须 `--force`，覆盖前自动再备份当前数据库到 `<home>/backups/`。
  - `export --class-id ID [--format json|csv] [--out DIR]`：导出班级信息、学生、错题卡片（含调度状态与知识点）与复习记录；CSV 使用 UTF-8 BOM，Excel 直接打开中文不乱码；默认输出到 `<home>/exports/`。

### 改进

- `Card` 只读模型补充 `source_draft_id` 字段（数据库列原已存在），供撤销确认校验卡片来源。
- 文档同步更新：README、`docs/教师手册.md`（改错/撤销/备份导出步骤与 Q7/Q8）、`docs/架构与契约.md`（API 表、失败语义、模块图）、`docs/验收与验证记录.md`。

### 验证

- `pytest` 由 74 项增至 **83 项**（较 v0.1.0 新增 9 项），全部通过；`ruff check wengu tests corpora` 零告警。
- 真实 Chrome 页面走查：编辑弹层保存（卡片 #1 题干/难度更新并与 API 一致）、确认入库后「撤销上次确认」（卡片 28→29→28、待校对 12→11→12）均通过，无浏览器异常。
- 已知限制不变：真实 Tesseract / PaddleOCR 精度未实测；未提供 exe/离线安装包；批量录入对错提交后的“撤销提交”尚未实现。

## [v0.1.0] - 2026-12-23

首个可运行版本：依据《开源项目设计：温故（WenGu）—— 本地优先的错题循环复习与纸质组卷工具》，将五人团队方案落地为单机可用的实际项目。

### 新增功能

- **图像流水线**：小角度倾斜矫正、投影切题、OCR 插件注册表（Tesseract / PaddleOCR 适配器 + `sidecar` 演示替身）、待校对草稿入队；语料库切题 F1 / IoU、倾斜误差与字符准确率评估。
- **错题卡片与标签**：层级知识点树与示例标签包（25 个节点）、错因四分法、难度与掌握度、班级共性 / 个人归属、来源草稿追溯；校对确认与忽略的原子事务。
- **间隔重复调度**：SM-2 教学化改造（二分对错映射质量分、1→3 天起步、42 天上限、连续 4 次答对视为已掌握且间隔至少 28 天）、批量对错录入单事务、到期队列与优先级、16 周确定性学期仿真。
- **组卷与打印**：班级共性错题卷、个人差异卷、一键 `weekly` 周包；A4 版式（题干自动换行、作答留白随行数增加并封顶、答案独立成页且题号一一对应、中文字体自动探测与 CID 回退）。
- **学情报告**：一页 A4 PDF 与 Markdown，按主知识点统计错题数 / 占比 / 复习错误率 / 主要错因并给出教学建议；**不含任何学生排名或个人成绩**。
- **本地 Web 校对台**：仅绑定回环地址，提供待校对录入（题块预览、OCR 初稿、快捷键）与批量录入对错，静态资源零外部依赖。
- **统一命令行**：`init`、`class`、`student`、`intake`、`drafts`、`cards`、`queue`、`grade`、`paper`、`report`、`eval-corpora`、`simulate`、`seed-demo`、`web`、`demo`。
- **工程化与文档**：自造扫描语料库（规避试卷版权）、一键端到端演示、Windows 双击脚本、教师手册、架构与契约、数据模型、调度引擎的教育学依据、验收与验证记录。

### 安全与可靠性

- Web 服务校验回环 `Host` 头（防 DNS Rebinding）、写接口强制 `application/json`（防跨站表单伪造）、下发 CSP / `nosniff` / `Referrer-Policy` 响应头，500 错误不向客户端泄露内部异常。
- `intake --force` 拒绝重跑已有“已确认”草稿的批次，保护 `source_draft_id` 追溯链；裁切图使用随机短令牌避免覆盖旧图，写库成功后才清理旧图。
- `wengu demo --out` 仅清理带 `.wengu_demo_generated` 标记的目录，避免误删教师已有资料。
- 列表、到期队列与学情报告消除 N+1 查询，日期过滤下推至 SQL。

### 质量验证

- 74 项 `pytest` 测试全部通过（含 100 题 PDF 逐字符边界与题号/答案对应回归、Web API 安全边界、CLI 真实子进程入口、演示目录保护）。
- `ruff check wengu tests corpora` 零告警。
- GitHub Actions CI：`windows-latest` × Python `3.10` / `3.13`，执行安装、lint、全量测试与 `demo` 冒烟。

### 已知限制

- 真实 Tesseract / PaddleOCR 识别精度尚未在安装环境实测；演示与测试中的 100% 识别率来自 `sidecar` 替身引擎，不代表真实 OCR 精度。
- 尚未提供 exe 或离线安装包；未在实体打印机上测试；尚未由非技术教师按手册独立完成安装到打印的全流程；真实课堂 4 周以上试点未开展。
- 班级共性错题卡按班级维护一条调度状态；入库后的卡片编辑与撤销提交尚未实现。
- 校对界面一次选择一个主知识点（数据层支持多知识点）。

[v0.1.0]: https://github.com/KlldYKG/wengu/releases/tag/v0.1.0
[v0.2.0]: https://github.com/KlldYKG/wengu/releases/tag/v0.2.0
[v0.2.1]: https://github.com/KlldYKG/wengu/releases/tag/v0.2.1
[v0.3.0]: https://github.com/KlldYKG/wengu/releases/tag/v0.3.0
