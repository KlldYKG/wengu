"""领域模型与枚举：跨模块共享的数据契约（不依赖数据库或第三方库）。

三人/五人协作时，本文件与 schema.sql 一起构成“卡片数据 Schema”契约。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Cause(str, Enum):
    """错因四分法（教育学中的错误分类框架，首版固定四类）。"""

    KNOWLEDGE_GAP = "knowledge_gap"
    MISREAD = "misread"
    CALCULATION = "calculation"
    EXPRESSION = "expression"

    @property
    def label(self) -> str:
        return CAUSE_LABELS[self.value]


CAUSE_LABELS: dict[str, str] = {
    Cause.KNOWLEDGE_GAP.value: "知识没掌握",
    Cause.MISREAD.value: "审题失误",
    Cause.CALCULATION.value: "计算错误",
    Cause.EXPRESSION.value: "表达不规范",
}

CAUSE_DESCRIPTIONS: dict[str, str] = {
    Cause.KNOWLEDGE_GAP.value: "概念、公式或方法没有理解和记住",
    Cause.MISREAD.value: "看漏条件、看错问题或没按要求作答",
    Cause.CALCULATION.value: "思路正确，但运算过程出错",
    Cause.EXPRESSION.value: "会做但书写不完整、步骤或单位不规范",
}


def parse_cause(value: str | Cause) -> Cause:
    if isinstance(value, Cause):
        return value
    try:
        return Cause(str(value).strip())
    except ValueError as exc:
        allowed = "、".join(f"{c.value}（{c.label}）" for c in Cause)
        raise ValueError(f"未知错因 {value!r}，可选值：{allowed}") from exc


class Grade(str, Enum):
    """教师在纸质复习后批量录入的二分结果。"""

    CORRECT = "correct"
    INCORRECT = "incorrect"

    @property
    def label(self) -> str:
        return GRADE_LABELS[self.value]


GRADE_LABELS: dict[str, str] = {"correct": "答对", "incorrect": "答错"}


def parse_grade(value: str | Grade) -> Grade:
    if isinstance(value, Grade):
        return value
    text = str(value).strip().lower()
    aliases = {
        "correct": Grade.CORRECT,
        "c": Grade.CORRECT,
        "right": Grade.CORRECT,
        "对": Grade.CORRECT,
        "答对": Grade.CORRECT,
        "incorrect": Grade.INCORRECT,
        "i": Grade.INCORRECT,
        "wrong": Grade.INCORRECT,
        "错": Grade.INCORRECT,
        "答错": Grade.INCORRECT,
    }
    if text in aliases:
        return aliases[text]
    raise ValueError(f"未知结果 {value!r}，可选值：correct / incorrect（对 / 错）")


class DraftStatus(str, Enum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class PaperKind(str, Enum):
    COMMON = "common"
    PERSONAL = "personal"

    @property
    def label(self) -> str:
        return "共性错题卷" if self is PaperKind.COMMON else "个人差异卷"


class CardStatus(str, Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"


# 卡片是否允许“未标注知识点”：允许，但报告中计入“未标注”，便于暴露数据质量问题。
UNLABELED_POINT_PATH = "未标注知识点"


@dataclass(frozen=True)
class ClassRoom:
    id: int
    name: str
    grade: str = ""


@dataclass(frozen=True)
class Student:
    id: int
    class_id: int
    name: str
    student_no: str = ""


@dataclass(frozen=True)
class KnowledgePoint:
    id: int
    name: str
    parent_id: int | None
    path: str
    sort_order: int = 0

    @property
    def depth(self) -> int:
        return self.path.count("/")


@dataclass(frozen=True)
class CardKnowledgePoint:
    point_id: int
    path: str
    is_primary: bool = False


@dataclass(frozen=True)
class Card:
    id: int
    class_id: int
    student_id: int | None
    stem: str
    answer: str
    analysis: str
    cause: Cause
    difficulty: int
    status: str
    mastery: int
    created_at: str
    updated_at: str
    knowledge_points: tuple[CardKnowledgePoint, ...] = field(default_factory=tuple)
    source_draft_id: int | None = None

    @property
    def primary_point(self) -> CardKnowledgePoint | None:
        for kp in self.knowledge_points:
            if kp.is_primary:
                return kp
        return self.knowledge_points[0] if self.knowledge_points else None

    @property
    def scope(self) -> str:
        return "common" if self.student_id is None else "personal"


@dataclass(frozen=True)
class Draft:
    id: int
    batch_id: int
    class_id: int
    region_index: int
    source_image: str
    crop_path: str
    bbox: tuple[int, int, int, int]
    ocr_text: str
    ocr_confidence: float | None
    engine: str
    status: DraftStatus
    created_at: str
    confirmed_card_id: int | None = None


@dataclass(frozen=True)
class PaperRecord:
    id: int
    class_id: int
    kind: PaperKind
    student_id: int | None
    title: str
    paper_date: str
    question_count: int
    card_ids: tuple[int, ...]
    pdf_path: str
    created_at: str
