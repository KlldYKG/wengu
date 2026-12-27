"""数据维护测试：一致性备份、恢复（含覆盖前自动备份）与 JSON / CSV 导出。"""

from __future__ import annotations

import csv
import json
import sqlite3

import pytest

from wengu.cards import repository as repo
from wengu.config import Settings
from wengu.db import connect
from wengu.maintenance import backup_database, export_class_data, restore_database
from wengu.scheduler.service import grade_batch


def _seed(conn, classroom):
    class_id = classroom["class_id"]
    stu_a = classroom["student_ids"][0]
    points = classroom["points"]
    with conn:
        common_id = repo.create_card(
            conn, class_id=class_id, stem="共性题：1 + 1 = ______。", answer="2",
            cause="calculation", knowledge_point_ids=[points["数学/数与代数/有理数运算"]],
            difficulty=2, created_on="2026-12-10",
        )
        personal_id = repo.create_card(
            conn, class_id=class_id, stem="个人题：解方程 x + 1 = 2。", answer="x = 1",
            cause="knowledge_gap", knowledge_point_ids=[points["数学/数与代数/一元一次方程"]],
            difficulty=3, student_id=stu_a, created_on="2026-12-11",
        )
    grade_batch(conn, [(common_id, "correct")], "2026-12-12")
    return common_id, personal_id


def test_backup_and_restore_roundtrip(settings, conn, classroom, tmp_path):
    common_id, personal_id = _seed(conn, classroom)
    backup_dir = tmp_path / "bk"

    report = backup_database(settings, out_dir=backup_dir, name="snap")
    backup_path = backup_dir / "snap.db"
    assert report["path"] == str(backup_path) and backup_path.exists()
    assert report["integrity"] == "ok" and report["size_bytes"] == backup_path.stat().st_size
    assert report["counts"] == {"classes": 1, "students": 2, "cards": 2, "reviews": 1}

    # 备份文件可独立打开并包含完整数据
    snap = sqlite3.connect(str(backup_path))
    try:
        assert snap.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert snap.execute("SELECT COUNT(*) FROM cards").fetchone()[0] == 2
        assert snap.execute("SELECT answer FROM cards WHERE id = ?", (common_id,)).fetchone()[0] == "2"
    finally:
        snap.close()

    # 默认命名带时间戳；同名不覆盖；名称不允许包含路径
    second = backup_database(settings, out_dir=backup_dir)
    assert second["path"] != report["path"] and second["path"].endswith(".db")
    with pytest.raises(ValueError, match="已存在"):
        backup_database(settings, out_dir=backup_dir, name="snap")
    with pytest.raises(ValueError, match="不能包含路径"):
        backup_database(settings, out_dir=backup_dir, name="../evil")
    with pytest.raises(ValueError, match="不能包含路径"):
        backup_database(settings, out_dir=backup_dir, name="sub/snap")

    # 数据库不存在时不创建空文件
    missing_settings = Settings.load(home=tmp_path / "not_inited")
    with pytest.raises(FileNotFoundError, match="数据库不存在"):
        backup_database(missing_settings)

    # 改动当前数据库
    with conn:
        repo.update_card(conn, common_id, stem="被改坏的题干")
        extra_id = repo.create_card(
            conn, class_id=classroom["class_id"], stem="新增题", answer="E", cause="misread"
        )
    assert len(repo.list_cards(conn, class_id=classroom["class_id"])) == 3

    # 未加 force：拒绝覆盖，且当前数据库保持不变
    with pytest.raises(ValueError, match="--force"):
        restore_database(settings, backup_path)
    assert len(repo.list_cards(conn, class_id=classroom["class_id"])) == 3
    assert repo.get_card(conn, common_id).stem == "被改坏的题干"
    conn.close()

    # 加 force：覆盖前自动备份当前数据库，再恢复到备份快照
    restored = restore_database(settings, backup_path, force=True)
    assert restored["integrity"] == "ok"
    assert restored["counts"] == {"classes": 1, "students": 2, "cards": 2, "reviews": 1}
    assert restored["safety_backup"] is not None and str(restored["safety_backup"]).endswith(".db")
    safety_path = restored["safety_backup"]
    safety = sqlite3.connect(safety_path)
    try:
        assert safety.execute("SELECT COUNT(*) FROM cards").fetchone()[0] == 3  # 覆盖前数据被保住
        assert safety.execute("SELECT stem FROM cards WHERE id = ?", (common_id,)).fetchone()[0] == "被改坏的题干"
    finally:
        safety.close()

    conn2 = connect(settings.db_path)
    try:
        assert len(repo.list_cards(conn2, class_id=classroom["class_id"])) == 2
        assert repo.get_card(conn2, common_id).stem == "共性题：1 + 1 = ______。"
        assert repo.get_card(conn2, personal_id).student_id == classroom["student_ids"][0]
        assert conn2.execute("SELECT COUNT(*) FROM cards WHERE id = ?", (extra_id,)).fetchone()[0] == 0
    finally:
        conn2.close()

    # 恢复到不存在数据库的全新 home（无需 force）
    fresh = Settings.load(home=tmp_path / "fresh_home")
    fresh_report = restore_database(fresh, backup_path)
    assert fresh_report["safety_backup"] is None
    fresh_conn = connect(fresh.db_path)
    try:
        assert fresh_conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0] == 2
    finally:
        fresh_conn.close()


def test_restore_rejects_bad_sources(settings, conn, classroom, tmp_path):
    _seed(conn, classroom)
    conn.close()

    with pytest.raises(FileNotFoundError, match="备份文件不存在"):
        restore_database(settings, tmp_path / "nope.db")

    not_db = tmp_path / "not_a_db.db"
    not_db.write_text("this is not sqlite", encoding="utf-8")
    with pytest.raises(ValueError, match="不是有效的 SQLite"):
        restore_database(settings, not_db)

    empty_db = tmp_path / "empty_sqlite.db"
    plain = sqlite3.connect(str(empty_db))
    plain.execute("CREATE TABLE t(x INTEGER)")
    plain.commit()
    plain.close()
    with pytest.raises(ValueError, match="缺少数据表"):
        restore_database(settings, empty_db, force=True)

    with pytest.raises(ValueError, match="同一个文件"):
        restore_database(settings, settings.db_path, force=True)

    # 失败的恢复（非法备份）不应破坏现有数据库
    check = connect(settings.db_path)
    try:
        assert check.execute("SELECT COUNT(*) FROM cards").fetchone()[0] == 2
    finally:
        check.close()


def test_export_class_data_json_and_csv(settings, conn, classroom, tmp_path):
    class_id = classroom["class_id"]
    common_id, personal_id = _seed(conn, classroom)
    with conn:
        repo.update_card(conn, common_id, analysis="1 加 1 等于 2。")

    json_dir = tmp_path / "json_out"
    result = export_class_data(conn, class_id, out_dir=json_dir, fmt="json")
    json_path = json_dir / f"class{class_id}_export.json"
    assert result["files"] == [str(json_path)]
    assert result["counts"] == {"students": 2, "cards": 2, "reviews": 1}
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["schema"] == "wengu-export-v1"
    assert payload["class"]["name"] == "测试班" and payload["class"]["grade"] == "七年级"
    assert [s["name"] for s in payload["students"]] == ["学生甲", "学生乙"]
    cards_by_id = {c["id"]: c for c in payload["cards"]}
    assert set(cards_by_id) == {common_id, personal_id}
    common = cards_by_id[common_id]
    assert common["scope"] == "common" and common["student_name"] is None
    assert common["cause_label"] == "计算错误" and common["answer"] == "2"
    assert common["analysis"] == "1 加 1 等于 2。"
    assert common["primary_point_path"] == "数学/数与代数/有理数运算"
    assert [kp["path"] for kp in common["knowledge_points"]] == ["数学/数与代数/有理数运算"]
    assert common["due_date"] == "2026-12-13" and common["total_reviews"] == 1
    assert common["mastered"] is False and common["created_at"] and "source_draft_id" in common
    personal = cards_by_id[personal_id]
    assert personal["scope"] == "personal" and personal["student_name"] == "学生甲"
    assert len(payload["reviews"]) == 1
    assert payload["reviews"][0]["card_id"] == common_id and payload["reviews"][0]["grade"] == "correct"

    csv_dir = tmp_path / "csv_out"
    result = export_class_data(conn, class_id, out_dir=csv_dir, fmt="csv")
    cards_csv = csv_dir / f"class{class_id}_cards.csv"
    reviews_csv = csv_dir / f"class{class_id}_reviews.csv"
    assert result["files"] == [str(cards_csv), str(reviews_csv)]
    assert cards_csv.read_bytes().startswith(b"\xef\xbb\xbf")  # UTF-8 BOM：Excel 直接打开不乱码
    assert reviews_csv.read_bytes().startswith(b"\xef\xbb\xbf")
    with cards_csv.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2 and rows[0]["id"] == str(common_id)
    assert rows[0]["stem"] == "共性题：1 + 1 = ______。"
    assert rows[0]["knowledge_points"] == "数学/数与代数/有理数运算"
    assert rows[0]["mastered"] == "0" and rows[0]["scope"] == "common"
    assert rows[1]["student_name"] == "学生甲" and rows[1]["scope"] == "personal"
    assert rows[1]["due_date"] == "2026-12-11" and rows[1]["total_reviews"] == "0"
    with reviews_csv.open(encoding="utf-8-sig", newline="") as handle:
        review_rows = list(csv.DictReader(handle))
    assert len(review_rows) == 1
    assert review_rows[0]["card_id"] == str(common_id)
    assert review_rows[0]["grade"] == "correct" and review_rows[0]["reviewed_on"] == "2026-12-12"

    with pytest.raises(ValueError, match="导出格式"):
        export_class_data(conn, class_id, out_dir=tmp_path / "bad", fmt="xml")
    with pytest.raises(ValueError, match="班级不存在"):
        export_class_data(conn, 99999, out_dir=tmp_path / "bad2", fmt="json")
