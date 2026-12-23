"""pytest 共享夹具：所有测试使用临时目录，不触碰真实学生数据。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from wengu.cards.repository import create_class, create_student  # noqa: E402
from wengu.cards.tags import import_label_pack, list_knowledge_points, load_label_pack  # noqa: E402
from wengu.config import Settings  # noqa: E402
from wengu.db import connect, init_db  # noqa: E402


@pytest.fixture(scope="session")
def project_root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def corpora_dir(project_root: Path) -> Path:
    return project_root / "corpora"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = Settings.load(home=tmp_path / "wengu_data")
    s.ensure_dirs()
    return s


@pytest.fixture
def conn(settings: Settings):
    connection = connect(settings.db_path)
    init_db(connection)
    with connection:
        import_label_pack(connection, load_label_pack())
    yield connection
    connection.close()


@pytest.fixture
def classroom(conn):
    with conn:
        class_id = create_class(conn, "测试班", "七年级")
        student_a = create_student(conn, class_id, "学生甲", "01")
        student_b = create_student(conn, class_id, "学生乙", "02")
    points = {p.path: p.id for p in list_knowledge_points(conn)}
    return {
        "class_id": class_id,
        "student_ids": [student_a, student_b],
        "points": points,
    }
