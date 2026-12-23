"""运行配置：数据目录、调度参数与试卷版式。

所有教育学习参数集中在此处（而不是散落在各模块），便于按学段/学科调整：
- SchedulerConfig：SM-2 教学化改造的全部参数；
- PaperStyle：A4 试卷版式参数（单位 pt / mm）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_HOME_DIRNAME = "wengu_data"


@dataclass(frozen=True)
class SchedulerConfig:
    """SM-2 教学化改造参数（默认值面向一学期约 16~20 周、每周组卷的课堂节奏）。

    设计依据见 docs/调度引擎的教育学依据.md。修改本配置会改变调度结果，
    因此所有调度函数都显式接收配置对象，测试使用固定配置以保证可复现。
    """

    initial_ef: float = 2.5
    min_ef: float = 1.3
    max_ef: float = 2.8
    # 前两次答对后的间隔：1 天、3 天（短于 Anki 的 6 天，适配每周一张卷）
    first_interval: int = 1
    second_interval: int = 3
    # 答错后的最小复现间隔（次日复现）
    lapse_interval: int = 1
    # 间隔上限（约 6 周），防止排到下学期，也避免已掌握题被过度安排
    max_interval: int = 42
    # 连续答对达到该次数即视为“已掌握”，间隔至少拉到 mastered_interval
    mastered_streak: int = 4
    mastered_interval: int = 28
    # 教师只批量录入“答对/答错”，映射到 SM-2 的 0~5 质量分
    quality_correct: int = 4
    quality_incorrect: int = 2


@dataclass(frozen=True)
class PaperStyle:
    """A4 复习卷版式参数。"""

    page_width_mm: float = 210.0
    page_height_mm: float = 297.0
    margin_lr_mm: float = 18.0
    margin_top_mm: float = 17.0
    margin_bottom_mm: float = 17.0
    title_size: float = 16.0
    meta_size: float = 10.5
    body_size: float = 11.5
    body_leading: float = 18.0
    answer_size: float = 11.0
    answer_leading: float = 16.5
    small_size: float = 8.5
    # 作答留白：单行题至少 min_answer_mm；题干每多一行增加 answer_extra_per_line_mm，封顶 max_answer_mm
    min_answer_mm: float = 34.0
    answer_extra_per_line_mm: float = 5.0
    max_answer_mm: float = 68.0
    # 每周复习卷默认题量
    default_paper_size: int = 12


@dataclass
class Settings:
    """一次运行所需的全部路径与参数。"""

    home: Path
    db_path: Path
    scheduler: SchedulerConfig = field(default_factory=SchedulerConfig)
    paper: PaperStyle = field(default_factory=PaperStyle)
    font_path: Path | None = None

    @property
    def crops_dir(self) -> Path:
        return self.home / "crops"

    @property
    def papers_dir(self) -> Path:
        return self.home / "papers"

    @property
    def reports_dir(self) -> Path:
        return self.home / "reports"

    def ensure_dirs(self) -> None:
        for directory in (self.home, self.crops_dir, self.papers_dir, self.reports_dir):
            directory.mkdir(parents=True, exist_ok=True)

    @classmethod
    def load(
        cls,
        home: str | os.PathLike[str] | None = None,
        db_path: str | os.PathLike[str] | None = None,
        font_path: str | os.PathLike[str] | None = None,
    ) -> Settings:
        """解析配置。

        优先级：显式参数 > 环境变量（WENGU_HOME / WENGU_DB / WENGU_FONT）> 当前目录下 wengu_data/。
        """
        raw_home = home or os.environ.get("WENGU_HOME") or (Path.cwd() / DEFAULT_HOME_DIRNAME)
        resolved_home = Path(raw_home).expanduser().resolve()
        raw_db = db_path or os.environ.get("WENGU_DB")
        resolved_db = Path(raw_db).expanduser().resolve() if raw_db else resolved_home / "wengu.db"
        raw_font = font_path or os.environ.get("WENGU_FONT")
        resolved_font = Path(raw_font).expanduser().resolve() if raw_font else None
        return cls(home=resolved_home, db_path=resolved_db, font_path=resolved_font)
