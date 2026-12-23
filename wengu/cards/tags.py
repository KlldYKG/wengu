"""知识点标签树与示例标签包导入（B 角色）。

- 知识点采用“自定义层级树”，不内置全国教材目录；
- 标签以路径字符串唯一标识，如 ``数学/一元一次方程/移项与合并同类项``；
- 错因四分法固定为知识没掌握 / 审题失误 / 计算错误 / 表达不规范。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..models import KnowledgePoint

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LABEL_PACK_PATH = PROJECT_ROOT / "corpora" / "label_pack.json"

# 当项目根目录缺少 corpora/label_pack.json 时使用的最小兜底标签包（如作为库安装后）
BUILTIN_LABEL_PACK: dict[str, Any] = {
    "name": "内置最小标签包",
    "knowledge": [
        {
            "name": "数学",
            "children": [
                {"name": "数与代数", "children": [{"name": "有理数运算"}, {"name": "一元一次方程"}]},
                {"name": "图形与几何", "children": [{"name": "角的计算"}]},
            ],
        },
        {
            "name": "语文",
            "children": [{"name": "古诗文默写"}, {"name": "病句修改"}],
        },
        {
            "name": "英语",
            "children": [{"name": "一般现在时"}, {"name": "名词单复数"}],
        },
    ],
}


def load_label_pack(path: str | Path | None = None) -> dict[str, Any]:
    """读取标签包 JSON；显式路径不存在时报错，默认路径不存在时回退到内置标签包。"""
    if path is not None:
        pack_path = Path(path)
        if not pack_path.exists():
            raise FileNotFoundError(f"找不到标签包文件：{pack_path}")
        return json.loads(pack_path.read_text(encoding="utf-8"))
    if DEFAULT_LABEL_PACK_PATH.exists():
        return json.loads(DEFAULT_LABEL_PACK_PATH.read_text(encoding="utf-8"))
    return BUILTIN_LABEL_PACK


def ensure_point(conn, path: str) -> int:
    """确保路径对应的知识点存在（逐级创建），返回叶子节点 id。不提交事务。"""
    if not isinstance(path, str):
        raise ValueError("知识点路径必须是字符串，例如：数学/一元一次方程/移项与合并同类项")
    segments = [segment.strip() for segment in path.replace("／", "/").split("/") if segment.strip()]
    if not segments:
        raise ValueError("知识点路径不能为空")
    parent_id: int | None = None
    current_path = ""
    point_id: int | None = None
    for segment in segments:
        current_path = f"{current_path}/{segment}" if current_path else segment
        row = conn.execute("SELECT id FROM knowledge_points WHERE path = ?", (current_path,)).fetchone()
        if row is not None:
            point_id = int(row["id"])
        else:
            sort_row = conn.execute(
                "SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_sort FROM knowledge_points WHERE parent_id IS ?",
                (parent_id,),
            ).fetchone()
            cursor = conn.execute(
                "INSERT INTO knowledge_points(name, parent_id, path, sort_order) VALUES(?, ?, ?, ?)",
                (segment, parent_id, current_path, int(sort_row["next_sort"])),
            )
            point_id = int(cursor.lastrowid)
        parent_id = point_id
    assert point_id is not None
    return point_id


def import_label_pack(conn, pack: dict[str, Any] | None = None) -> int:
    """导入层级标签包，返回本次新建的知识点数量；已存在的路径跳过（幂等）。不提交事务。"""
    pack = pack if pack is not None else load_label_pack()
    nodes = pack.get("knowledge", [])
    if not isinstance(nodes, list):
        raise ValueError("标签包格式错误：knowledge 必须是数组")

    created = 0

    def walk(items: list[dict[str, Any]], parent_path: str) -> None:
        nonlocal created
        for item in items:
            name = str(item.get("name", "")).strip()
            if not name:
                raise ValueError("标签包中存在空的知识点名称")
            path = f"{parent_path}/{name}" if parent_path else name
            exists = conn.execute("SELECT 1 FROM knowledge_points WHERE path = ?", (path,)).fetchone()
            ensure_point(conn, path)
            if exists is None:
                created += 1
            children = item.get("children", [])
            if children:
                walk(children, path)

    walk(nodes, "")
    return created


def list_knowledge_points(conn) -> list[KnowledgePoint]:
    """按导入/创建顺序（即树的深度优先顺序）返回全部知识点。"""
    rows = conn.execute("SELECT id, name, parent_id, path, sort_order FROM knowledge_points ORDER BY id").fetchall()
    return [
        KnowledgePoint(
            id=int(row["id"]),
            name=row["name"],
            parent_id=int(row["parent_id"]) if row["parent_id"] is not None else None,
            path=row["path"],
            sort_order=int(row["sort_order"]),
        )
        for row in rows
    ]


def resolve_point(conn, ref: int | str) -> KnowledgePoint:
    """把 id、数字字符串、完整路径或唯一名称解析为知识点。"""
    points = list_knowledge_points(conn)
    by_id = {p.id: p for p in points}
    if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().isdigit()):
        point_id = int(ref)
        if point_id in by_id:
            return by_id[point_id]
        raise ValueError(f"知识点不存在：id={point_id}")
    text = str(ref).strip().replace("／", "/")
    for point in points:
        if point.path == text:
            return point
    name_matches = [p for p in points if p.name == text]
    if len(name_matches) == 1:
        return name_matches[0]
    if len(name_matches) > 1:
        paths = "；".join(p.path for p in name_matches[:5])
        raise ValueError(f"知识点名称「{text}」不唯一，请使用完整路径：{paths}")
    raise ValueError(f"找不到知识点「{text}」，请先在标签树中创建或核对名称")
