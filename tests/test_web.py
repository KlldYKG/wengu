"""本地 Web 服务测试：静态页、校对 API、批量对错 API、原子性与绑定限制。"""

from __future__ import annotations

import http.client
import json
import sqlite3
import threading
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from wengu.cards import repository as repo
from wengu.pipeline.intake import intake_scan
from wengu.web.server import create_server, server_url


def _http(url: str, method: str = "GET", payload=None):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read()
            body = json.loads(raw.decode("utf-8")) if "application/json" in response.headers.get("Content-Type", "") else raw
            return response.status, body, dict(response.headers)
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = raw
        return error.code, body, dict(error.headers)


@pytest.fixture
def web_server(conn, classroom, settings, corpora_dir):
    report = intake_scan(
        conn,
        corpora_dir / "scans" / "sample_chinese_01.png",
        class_id=classroom["class_id"],
        settings=settings,
        engine_name="sidecar",
    )
    server = create_server(settings, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(
            base=server_url(server),
            server=server,
            report=report,
            classroom=classroom,
            conn=conn,
            settings=settings,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_remote_binding_is_refused_by_default(settings):
    with pytest.raises(ValueError, match="回环"):
        create_server(settings, host="0.0.0.0", port=0)


def test_static_pages_and_meta(web_server):
    base = web_server.base
    status, body, headers = _http(f"{base}/")
    assert status == 200
    html = body.decode("utf-8")
    assert "温故" in html and "本地校对台" in html and "/static/app.js" in html and "/static/style.css" in html
    assert "https://" not in html and "http://" not in html  # 零外部资源，离线可用
    assert "text/html" in headers["Content-Type"]
    assert headers.get("Cache-Control") == "no-cache"
    assert headers.get("X-Content-Type-Options") == "nosniff"
    csp = headers.get("Content-Security-Policy", "")
    assert "default-src 'self'" in csp and "script-src 'self'" in csp and "frame-ancestors 'none'" in csp

    status, css, headers = _http(f"{base}/static/style.css")
    assert status == 200 and b"--brand" in css and "text/css" in headers["Content-Type"]
    assert headers.get("Cache-Control") == "no-cache"  # 本地资源不做强缓存，升级后立即生效
    status, js, headers = _http(f"{base}/static/app.js")
    assert status == 200 and b"/api/drafts" in js and "javascript" in headers["Content-Type"]
    assert headers.get("Cache-Control") == "no-cache"

    status, body, _ = _http(f"{base}/favicon.ico")
    assert status == 204
    status, body, _ = _http(f"{base}/api/not-exist")
    assert status == 404 and body["error"] == "接口不存在"
    status, body, _ = _http(f"{base}/not-a-page")
    assert status == 404

    status, meta, _ = _http(f"{base}/api/meta")
    assert status == 200
    assert [c["name"] for c in meta["classes"]] == ["测试班"]
    assert [s["name"] for s in meta["classes"][0]["students"]] == ["学生甲", "学生乙"]
    assert len(meta["knowledge_points"]) >= 20
    assert all({"id", "name", "path", "parent_id", "depth"} <= set(p) for p in meta["knowledge_points"])
    assert [c["value"] for c in meta["causes"]] == ["knowledge_gap", "misread", "calculation", "expression"]
    assert [c["label"] for c in meta["causes"]] == ["知识没掌握", "审题失误", "计算错误", "表达不规范"]
    assert meta["stats"]["pending_drafts"] == 5 and meta["stats"]["active_cards"] == 0


def test_draft_queue_image_confirm_validation_and_reject(web_server):
    base = web_server.base
    class_id = web_server.classroom["class_id"]
    point_id = web_server.classroom["points"]["语文/古诗文/古诗文默写"]
    stu_a = web_server.classroom["student_ids"][0]

    status, data, _ = _http(f"{base}/api/drafts?status=pending")
    assert status == 200 and len(data["drafts"]) == 5 and data["pending_count"] == 5
    first = data["drafts"][0]
    assert first["region_index"] == 0 and first["engine"] == "sidecar"
    assert first["image_url"] == f"/api/drafts/{first['id']}/image"
    assert first["ocr_text"].startswith("1. 补写诗句")

    status, image_bytes, headers = _http(f"{base}{first['image_url']}")
    assert status == 200 and image_bytes[:8] == b"\x89PNG\r\n\x1a\n" and headers["Content-Type"] == "image/png"
    status, error, _ = _http(f"{base}/api/drafts/9999/image")
    assert status == 400 and "草稿不存在" in error["error"]

    draft_id = first["id"]
    confirm_url = f"{base}/api/drafts/{draft_id}/confirm"
    valid_payload = {
        "stem": "1. 补写诗句：海内存知己，__________。",
        "answer": "天涯若比邻",
        "analysis": "出自王勃《送杜少府之任蜀州》。",
        "cause": "knowledge_gap",
        "knowledge_point_ids": [point_id],
        "difficulty": 2,
        "student_id": None,
        "reviewed_on": "2026-12-20",
    }

    # 各类非法请求 → 400 且草稿保持待校对
    invalid_payloads = [
        ({**valid_payload, "stem": "   "}, "题干不能为空"),
        ({**valid_payload, "cause": "lazy"}, "未知错因"),
        ({**valid_payload, "cause": None}, "错因"),
        ({**valid_payload, "difficulty": "abc"}, "difficulty"),
        ({**valid_payload, "difficulty": 9}, "难度"),
        ({**valid_payload, "knowledge_point_ids": "1"}, "数组"),
        ({**valid_payload, "knowledge_point_ids": [99999]}, "知识点不存在"),
        ({**valid_payload, "student_id": 999}, "学生不存在"),
    ]
    for payload, expected_message in invalid_payloads:
        status, error, _ = _http(confirm_url, "POST", payload)
        assert status == 400, payload
        assert expected_message in error["error"], (payload, error)
    status, error, _ = _http(f"{base}/api/drafts/9999/confirm", "POST", valid_payload)
    assert status == 400 and "草稿不存在" in error["error"]
    _, still_pending, _ = _http(f"{base}/api/drafts?status=pending")
    assert len(still_pending["drafts"]) == 5
    assert repo.list_cards(web_server.conn, class_id=class_id) == []

    # 正常确认 → 建卡、待校对减一
    status, result, _ = _http(confirm_url, "POST", valid_payload)
    assert status == 200 and result["ok"] is True and result["pending_remaining"] == 4
    card_id = result["card_id"]
    status, error, _ = _http(confirm_url, "POST", valid_payload)
    assert status == 400 and "不能重复校对" in error["error"]

    status, cards, _ = _http(f"{base}/api/cards?class_id={class_id}")
    assert status == 200 and len(cards["cards"]) == 1
    card = cards["cards"][0]
    assert card["id"] == card_id and card["stem"] == valid_payload["stem"] and card["answer"] == "天涯若比邻"
    assert card["scope"] == "common" and card["student_id"] is None
    assert card["cause_label"] == "知识没掌握" and card["mastery"] == 0
    assert card["primary_point_path"] == "语文/古诗文/古诗文默写"
    assert card["due_date"] == "2026-12-20" and card["total_reviews"] == 0 and card["mastered"] is False

    # 个人错题：必须选本班学生
    second_id = still_pending["drafts"][1]["id"]
    personal_payload = {
        **valid_payload,
        "stem": "2. 补写诗句：会当凌绝顶，__________。",
        "answer": "一览众山小",
        "knowledge_point_ids": [],
        "student_id": stu_a,
        "cause": "misread",
        "difficulty": 4,
    }
    status, result, _ = _http(
        f"{base}/api/drafts/{second_id}/confirm", "POST", {**personal_payload, "student_id": None}
    )
    assert status == 200 and result["pending_remaining"] == 3
    third_id = still_pending["drafts"][2]["id"]
    status, error, _ = _http(
        f"{base}/api/drafts/{third_id}/confirm", "POST", {**personal_payload, "student_id": 12345}
    )
    assert status == 400 and "学生不存在" in error["error"]
    status, result, _ = _http(f"{base}/api/drafts/{third_id}/confirm", "POST", personal_payload)
    assert status == 200 and result["pending_remaining"] == 2
    status, cards, _ = _http(f"{base}/api/cards?class_id={class_id}&scope=personal")
    assert status == 200 and len(cards["cards"]) == 1
    assert cards["cards"][0]["student_id"] == stu_a and cards["cards"][0]["difficulty"] == 4
    assert cards["cards"][0]["primary_point_path"] is None  # 未标注知识点也允许入库
    status, cards_all, _ = _http(f"{base}/api/cards?class_id={class_id}&scope=common")
    assert len(cards_all["cards"]) == 2

    # 忽略草稿（状态保留）
    fourth_id = still_pending["drafts"][3]["id"]
    status, result, _ = _http(f"{base}/api/drafts/{fourth_id}/reject", "POST", {})
    assert status == 200 and result["ok"] is True and result["pending_remaining"] == 1
    status, error, _ = _http(f"{base}/api/drafts/{fourth_id}/reject", "POST", {})
    assert status == 400 and "不能忽略" in error["error"]
    status, confirmed, _ = _http(f"{base}/api/drafts?status=confirmed")
    assert len(confirmed["drafts"]) == 3
    status, rejected, _ = _http(f"{base}/api/drafts?status=rejected")
    assert len(rejected["drafts"]) == 1
    status, error, _ = _http(f"{base}/api/drafts?status=bad")
    assert status == 400


def test_card_update_and_undo_confirm_api(web_server):
    base = web_server.base
    class_id = web_server.classroom["class_id"]
    point_a = web_server.classroom["points"]["语文/古诗文/古诗文默写"]
    point_b = web_server.classroom["points"]["数学/数与代数/一元一次方程"]
    stu_a = web_server.classroom["student_ids"][0]

    status, html, _ = _http(f"{base}/")
    assert status == 200 and b"card-edit-dialog" in html and b"btn-undo-confirm" in html

    _, pending, _ = _http(f"{base}/api/drafts?status=pending")
    drafts = pending["drafts"]
    assert len(drafts) == 5
    confirm_payload = {
        "stem": "1. 补写诗句：海内存知己，__________。",
        "answer": "天涯若比邻",
        "analysis": "出自王勃《送杜少府之任蜀州》。",
        "cause": "knowledge_gap",
        "knowledge_point_ids": [point_a],
        "difficulty": 2,
        "student_id": None,
        "reviewed_on": "2026-12-20",
    }
    status, r1, _ = _http(f"{base}/api/drafts/{drafts[0]['id']}/confirm", "POST", confirm_payload)
    assert status == 200
    card_id = r1["card_id"]
    status, r2, _ = _http(
        f"{base}/api/drafts/{drafts[1]['id']}/confirm", "POST",
        {**confirm_payload, "stem": "第二题", "reviewed_on": "2026-12-21"},
    )
    assert status == 200
    card2 = r2["card_id"]

    # meta 提供最近确认信息，供“撤销上次确认”按钮使用
    status, meta, _ = _http(f"{base}/api/meta")
    assert meta["stats"]["last_confirmed"] == {"draft_id": drafts[1]["id"], "card_id": card2}
    assert meta["stats"]["pending_drafts"] == 3 and meta["stats"]["active_cards"] == 2

    update_url = f"{base}/api/cards/{card_id}/update"
    # 非法更新 → 400 且不改变数据
    invalid = [
        ({}, "没有可更新"),
        ({"stem": "   "}, "题干不能为空"),
        ({"stem": 123}, "stem 必须是字符串"),
        ({"answer": None}, "answer 必须是字符串"),
        ({"cause": ""}, "错因"),
        ({"cause": "lazy"}, "未知错因"),
        ({"difficulty": "abc"}, "difficulty"),
        ({"difficulty": 9}, "难度"),
        ({"knowledge_point_ids": "1"}, "数组"),
        ({"knowledge_point_ids": [99999]}, "知识点不存在"),
        ({"student_id": 999}, "学生不存在"),
    ]
    for body, message in invalid:
        status, error, _ = _http(update_url, "POST", body)
        assert status == 400, body
        assert message in error["error"], (body, error)
    status, error, _ = _http(f"{base}/api/cards/99999/update", "POST", {"stem": "x"})
    assert status == 400 and "错题卡片不存在" in error["error"]
    _, cards_before, _ = _http(f"{base}/api/cards?class_id={class_id}")
    unchanged = next(c for c in cards_before["cards"] if c["id"] == card_id)
    assert unchanged["stem"] == confirm_payload["stem"] and unchanged["difficulty"] == 2
    assert unchanged["student_id"] is None and unchanged["primary_point_path"] == "语文/古诗文/古诗文默写"

    # 正常更新：内容 + 归属改为个人
    update_payload = {
        "stem": "修改后的题干：海内存知己，__________。",
        "answer": "天涯若比邻（改）",
        "analysis": "新解析",
        "cause": "misread",
        "knowledge_point_ids": [point_b],
        "difficulty": 5,
        "student_id": stu_a,
    }
    status, result, _ = _http(update_url, "POST", update_payload)
    assert status == 200 and result == {"ok": True, "card_id": card_id}
    _, cards_after, _ = _http(f"{base}/api/cards?class_id={class_id}")
    updated = next(c for c in cards_after["cards"] if c["id"] == card_id)
    assert updated["stem"] == update_payload["stem"] and updated["answer"] == update_payload["answer"]
    assert updated["analysis"] == "新解析" and updated["cause"] == "misread"
    assert updated["cause_label"] == "审题失误"
    assert updated["difficulty"] == 5 and updated["scope"] == "personal" and updated["student_id"] == stu_a
    assert updated["primary_point_path"] == "数学/数与代数/一元一次方程"
    assert updated["due_date"] == "2026-12-20" and updated["total_reviews"] == 0  # 编辑不影响调度状态

    # 只更新部分字段（不传 student_id / knowledge_point_ids）：其余保持不变
    status, _, _ = _http(update_url, "POST", {"answer": "只改答案"})
    assert status == 200
    _, cards_after2, _ = _http(f"{base}/api/cards?class_id={class_id}")
    partial = next(c for c in cards_after2["cards"] if c["id"] == card_id)
    assert partial["answer"] == "只改答案" and partial["student_id"] == stu_a
    assert partial["primary_point_path"] == "数学/数与代数/一元一次方程" and partial["difficulty"] == 5

    # 改为班级共性 + 清空知识点
    status, _, _ = _http(update_url, "POST", {"student_id": None, "knowledge_point_ids": []})
    assert status == 200
    _, cards_after3, _ = _http(f"{base}/api/cards?class_id={class_id}")
    common = next(c for c in cards_after3["cards"] if c["id"] == card_id)
    assert common["student_id"] is None and common["scope"] == "common" and common["primary_point_path"] is None

    # 撤销指定草稿：草稿回到 pending、卡片删除、队列计数恢复
    status, undo_result, _ = _http(f"{base}/api/drafts/{drafts[1]['id']}/undo", "POST", {})
    assert status == 200 and undo_result["ok"] is True
    assert undo_result["draft_id"] == drafts[1]["id"] and undo_result["card_id"] == card2
    assert undo_result["pending_remaining"] == 4
    _, pending_after, _ = _http(f"{base}/api/drafts?status=pending")
    assert len(pending_after["drafts"]) == 4
    assert drafts[1]["id"] in [d["id"] for d in pending_after["drafts"]]
    _, cards_now, _ = _http(f"{base}/api/cards?class_id={class_id}")
    assert [c["id"] for c in cards_now["cards"]] == [card_id]
    _, meta_after, _ = _http(f"{base}/api/meta")
    assert meta_after["stats"]["last_confirmed"] == {"draft_id": drafts[0]["id"], "card_id": card_id}

    # 无法撤销非法状态
    status, error, _ = _http(f"{base}/api/drafts/{drafts[2]['id']}/undo", "POST", {})
    assert status == 400 and "不是已确认状态" in error["error"]
    status, error, _ = _http(f"{base}/api/drafts/99999/undo", "POST", {})
    assert status == 400 and "草稿不存在" in error["error"]

    # 撤销最近一次（此时只剩 drafts[0] 的确认）
    status, undo_last, _ = _http(f"{base}/api/drafts/undo-last", "POST", {})
    assert status == 200 and undo_last["draft_id"] == drafts[0]["id"] and undo_last["card_id"] == card_id
    assert undo_last["pending_remaining"] == 5
    _, cards_empty, _ = _http(f"{base}/api/cards?class_id={class_id}")
    assert cards_empty["cards"] == []
    status, error, _ = _http(f"{base}/api/drafts/undo-last", "POST", {})
    assert status == 400 and "没有可撤销" in error["error"]
    status, error, _ = _http(f"{base}/api/drafts/undo-last", "POST", {"class_id": "abc"})
    assert status == 400 and "class_id" in error["error"]

    # 有复习记录的卡片不可撤销（400 且状态不变）
    status, r3, _ = _http(f"{base}/api/drafts/{drafts[0]['id']}/confirm", "POST", confirm_payload)
    assert status == 200
    reviewed_card = r3["card_id"]
    status, _, _ = _http(
        f"{base}/api/reviews/batch", "POST",
        {"reviewed_on": "2026-12-25", "entries": [{"card_id": reviewed_card, "grade": "correct"}]},
    )
    assert status == 200
    status, error, _ = _http(f"{base}/api/drafts/{drafts[0]['id']}/undo", "POST", {})
    assert status == 400 and "已有复习记录" in error["error"]
    _, cards_still, _ = _http(f"{base}/api/cards?class_id={class_id}")
    assert [c["id"] for c in cards_still["cards"]] == [reviewed_card]
    _, confirmed_drafts, _ = _http(f"{base}/api/drafts?status=confirmed")
    assert len(confirmed_drafts["drafts"]) == 1


def test_reviews_batch_api_is_atomic_and_updates_queue(web_server, tmp_path):
    base = web_server.base
    class_id = web_server.classroom["class_id"]
    point_id = web_server.classroom["points"]["数学/数与代数/一元一次方程"]
    _, pending, _ = _http(f"{base}/api/drafts?status=pending")
    drafts = pending["drafts"]
    payload = {
        "stem": "1. 补写诗句：海内存知己，__________。",
        "answer": "天涯若比邻",
        "cause": "calculation",
        "knowledge_point_ids": [point_id],
        "difficulty": 2,
        "reviewed_on": "2026-12-20",
    }
    _, r1, _ = _http(f"{base}/api/drafts/{drafts[0]['id']}/confirm", "POST", payload)
    _, r2, _ = _http(
        f"{base}/api/drafts/{drafts[1]['id']}/confirm", "POST",
        {**payload, "cause": "knowledge_gap", "difficulty": 4},
    )
    card1, card2 = r1["card_id"], r2["card_id"]
    batch_url = f"{base}/api/reviews/batch"

    # 非法请求均返回 400，且不改变任何卡片状态
    invalid_batches = [
        ({"entries": [{"card_id": card1, "grade": "correct"}]}, "reviewed_on"),
        ({"reviewed_on": "2026-12-25", "entries": []}, "非空数组"),
        ({"reviewed_on": "2026-12-25", "entries": [{"card_id": card1, "grade": "maybe"}]}, "correct 或 incorrect"),
        ({"reviewed_on": "2026-12-25", "entries": [{"card_id": "abc", "grade": "correct"}]}, "card_id"),
        ({"reviewed_on": "2026/12/25", "entries": [{"card_id": card1, "grade": "correct"}]}, "YYYY-MM-DD"),
        ({"reviewed_on": "2026-12-25", "entries": [{"card_id": card1, "grade": "correct"},
                                                    {"card_id": 99999, "grade": "incorrect"}]}, "不存在"),
    ]
    for body, message in invalid_batches:
        status, error, _ = _http(batch_url, "POST", body)
        assert status == 400, body
        assert message in error["error"], (body, error)
    status, cards_before, _ = _http(f"{base}/api/cards?class_id={class_id}")
    by_id = {c["id"]: c for c in cards_before["cards"]}
    assert by_id[card1]["total_reviews"] == 0 and by_id[card1]["mastery"] == 0
    assert by_id[card1]["due_date"] == "2026-12-20"

    # 正常批量录入
    status, result, _ = _http(
        batch_url, "POST",
        {"reviewed_on": "2026-12-25", "entries": [
            {"card_id": card1, "grade": "correct"},
            {"card_id": card2, "grade": "incorrect"},
        ]},
    )
    assert status == 200 and result["ok"] is True and len(result["outcomes"]) == 2
    o1, o2 = result["outcomes"]
    assert (o1["card_id"], o1["grade"], o1["interval_after"], o1["due_after"], o1["mastery_after"]) == (
        card1, "correct", 1, "2026-12-26", 47
    )
    assert (o2["card_id"], o2["grade"], o2["interval_after"], o2["due_after"], o2["ef_after"]) == (
        card2, "incorrect", 1, "2026-12-26", pytest.approx(2.18)
    )

    _, cards_after, _ = _http(f"{base}/api/cards?class_id={class_id}")
    by_id = {c["id"]: c for c in cards_after["cards"]}
    assert by_id[card1]["due_date"] == "2026-12-26" and by_id[card1]["mastery"] == 47
    assert by_id[card1]["total_reviews"] == 1 and by_id[card1]["last_grade"] == "correct"
    assert by_id[card2]["mastery"] == 15 and by_id[card2]["lapses"] == 1 and by_id[card2]["mastered"] is False

    # 到期队列：12-25 已无到期卡；12-26 两张到期，难题（card2）排前
    status, queue_empty, _ = _http(f"{base}/api/queue?class_id={class_id}&as_of=2026-12-25")
    assert status == 200 and queue_empty["items"] == []
    status, queue, _ = _http(f"{base}/api/queue?class_id={class_id}&as_of=2026-12-26")
    assert status == 200 and [item["card_id"] for item in queue["items"]] == [card2, card1]
    assert queue["items"][0]["overdue_days"] == 0 and queue["items"][0]["priority"] > queue["items"][1]["priority"]

    # 试卷记录接口
    status, papers, _ = _http(f"{base}/api/papers?class_id={class_id}")
    assert status == 200 and papers["papers"] == []
    from wengu.config import Settings
    from wengu.print.service import generate_common_paper

    record = generate_common_paper(
        web_server.conn, class_id=class_id, paper_date="2026-12-25", out_dir=tmp_path,
        size=10, settings=Settings.load(home=web_server.settings.home),
    )
    status, papers, _ = _http(f"{base}/api/papers?class_id={class_id}")
    assert status == 200 and len(papers["papers"]) == 1
    assert papers["papers"][0]["id"] == record.id and papers["papers"][0]["question_count"] == 2
    assert papers["papers"][0]["kind"] == "common"


def test_reviews_undo_last_api(web_server):
    base = web_server.base
    class_id = web_server.classroom["class_id"]
    point_id = web_server.classroom["points"]["数学/数与代数/一元一次方程"]
    _, pending, _ = _http(f"{base}/api/drafts?status=pending")
    drafts = pending["drafts"]
    payload = {
        "stem": "1. 解方程：x + 1 = 2。",
        "answer": "x = 1",
        "cause": "calculation",
        "knowledge_point_ids": [point_id],
        "difficulty": 2,
        "reviewed_on": "2026-12-20",
    }
    _, r1, _ = _http(f"{base}/api/drafts/{drafts[0]['id']}/confirm", "POST", payload)
    _, r2, _ = _http(
        f"{base}/api/drafts/{drafts[1]['id']}/confirm", "POST",
        {**payload, "stem": "2. 解方程：x + 2 = 4。", "answer": "x = 2", "reviewed_on": "2026-12-21"},
    )
    c1, c2 = r1["card_id"], r2["card_id"]

    _, meta_before, _ = _http(f"{base}/api/meta")
    assert meta_before["stats"]["last_review_batch"] is None
    _, cards_before, _ = _http(f"{base}/api/cards?class_id={class_id}")
    before_by_id = {c["id"]: c for c in cards_before["cards"]}
    assert before_by_id[c1]["due_date"] == "2026-12-20" and before_by_id[c1]["mastery"] == 0

    # 提交批量对错 → 返回 batch_id，meta 可查到最近批次
    status, result, _ = _http(
        f"{base}/api/reviews/batch", "POST",
        {"reviewed_on": "2026-12-25", "entries": [
            {"card_id": c1, "grade": "correct"},
            {"card_id": c2, "grade": "incorrect"},
        ]},
    )
    assert status == 200 and result["ok"] is True and isinstance(result["batch_id"], int)
    batch_id = result["batch_id"]
    _, meta_after, _ = _http(f"{base}/api/meta")
    assert meta_after["stats"]["last_review_batch"] == {
        "id": batch_id,
        "reviewed_on": "2026-12-25",
        "paper_id": None,
        "entry_count": 2,
        "created_at": meta_after["stats"]["last_review_batch"]["created_at"],
    }
    _, cards_graded, _ = _http(f"{base}/api/cards?class_id={class_id}")
    graded_by_id = {c["id"]: c for c in cards_graded["cards"]}
    assert graded_by_id[c1]["due_date"] == "2026-12-26" and graded_by_id[c1]["mastery"] == 47
    assert graded_by_id[c2]["mastery"] == 15 and graded_by_id[c2]["lapses"] == 1
    assert graded_by_id[c1]["total_reviews"] == 1 and graded_by_id[c2]["total_reviews"] == 1

    # 撤销最近一次批量录入 → 卡片调度状态与掌握度回到提交前，队列恢复
    status, undo, _ = _http(f"{base}/api/reviews/undo-last", "POST", {})
    assert status == 200 and undo["ok"] is True
    assert undo["batch_id"] == batch_id and undo["reviewed_on"] == "2026-12-25"
    assert undo["card_ids"] == [c1, c2] and undo["restored_count"] == 2
    _, cards_restored, _ = _http(f"{base}/api/cards?class_id={class_id}")
    restored_by_id = {c["id"]: c for c in cards_restored["cards"]}
    for card_id in (c1, c2):
        assert restored_by_id[card_id]["due_date"] == before_by_id[card_id]["due_date"]
        assert restored_by_id[card_id]["mastery"] == before_by_id[card_id]["mastery"]
        assert restored_by_id[card_id]["total_reviews"] == 0
        assert restored_by_id[card_id]["last_grade"] is None
    _, meta_restored, _ = _http(f"{base}/api/meta")
    assert meta_restored["stats"]["last_review_batch"] is None
    status, queue, _ = _http(f"{base}/api/queue?class_id={class_id}&as_of=2026-12-25")
    assert status == 200 and sorted(item["card_id"] for item in queue["items"]) == sorted([c1, c2])

    # 同一批不能重复撤销；无新提交时再撤销返回 400
    status, error, _ = _http(f"{base}/api/reviews/undo-last", "POST", {})
    assert status == 400 and "已经撤销" in error["error"]
    status, _, _ = _http(
        f"{base}/api/reviews/batch", "POST",
        {"reviewed_on": "2026-12-26", "entries": [{"card_id": c1, "grade": "correct"}]},
    )
    assert status == 200
    from wengu.scheduler.service import record_review

    # 之后该卡又有单条复习记录 → 该批拒绝撤销且数据保持不变
    record_review(web_server.conn, c1, "incorrect", "2026-12-27")
    status, error, _ = _http(f"{base}/api/reviews/undo-last", "POST", {})
    assert status == 400 and "更新的复习记录" in error["error"]
    _, meta_guard, _ = _http(f"{base}/api/meta")
    assert meta_guard["stats"]["last_review_batch"] is not None


def test_malformed_json_and_page_error_paths(web_server):
    base = web_server.base
    request = urllib.request.Request(
        f"{base}/api/reviews/batch", data=b"{not-json", method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(request, timeout=5)
    error = json.loads(exc_info.value.read().decode("utf-8"))
    assert exc_info.value.code == 400 and "JSON" in error["error"]
    status, body, _ = _http(f"{base}/api/queue")
    assert status == 400 and "class_id" in body["error"]
    status, body, _ = _http(f"{base}/api/queue?class_id=abc")
    assert status == 400 and "整数" in body["error"]


def _raw_request(port: int, method: str, path: str, *, body: bytes | None = None, headers: dict | None = None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        raw = response.read()
        return response.status, {key.lower(): value for key, value in response.getheaders()}, raw
    finally:
        connection.close()


def test_host_header_and_content_type_guards(web_server):
    """安全回归：防 DNS Rebinding / 跨站表单伪造，以及非法 Content-Type 拒绝。"""
    port = web_server.server.server_address[1]
    base = web_server.base
    _, pending_before, _ = _http(f"{base}/api/drafts?status=pending")
    assert len(pending_before["drafts"]) == 5

    # 伪造 Host（DNS Rebinding 场景）→ 403，且不返回任何业务数据
    status, headers, raw = _raw_request(port, "GET", "/api/meta", headers={"Host": "evil.example"})
    assert status == 403
    assert json.loads(raw)["error"].startswith("仅允许通过本机回环地址")
    assert "测试班" not in raw.decode("utf-8")
    assert headers.get("connection") == "close"

    # localhost 属于回环主机名，正常放行
    status, _, raw = _raw_request(port, "GET", "/api/meta", headers={"Host": f"localhost:{port}"})
    assert status == 200 and json.loads(raw)["classes"][0]["name"] == "测试班"

    # 伪造 Host 的写请求同样被拒绝，不产生副作用
    status, _, raw = _raw_request(
        port, "POST", "/api/drafts/1/reject", body=b"{}",
        headers={"Host": "evil.example", "Content-Type": "application/json"},
    )
    assert status == 403 and "回环" in json.loads(raw)["error"]

    # 跨站 <form> 可发送 text/plain 的“合法 JSON”请求体，必须按媒体类型拒绝（415）
    status, _, raw = _raw_request(
        port, "POST", "/api/drafts/1/reject", body=b"{}", headers={"Content-Type": "text/plain"}
    )
    assert status == 415 and "application/json" in json.loads(raw)["error"]
    status, _, raw = _raw_request(
        port, "POST", "/api/drafts/1/reject", body=b"{}", headers={"Content-Type": "application/x-www-form-urlencoded"}
    )
    assert status == 415
    _, pending_after_rejects, _ = _http(f"{base}/api/drafts?status=pending")
    assert len(pending_after_rejects["drafts"]) == 5  # 没有任何请求生效

    # 带 charset 参数的 application/json 仍被接受（兼容常见客户端）
    status, _, raw = _raw_request(
        port, "POST", "/api/drafts/1/reject", body=b"{}",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    assert status == 200 and json.loads(raw)["ok"] is True
    _, pending_after, _ = _http(f"{base}/api/drafts?status=pending")
    assert len(pending_after["drafts"]) == 4


def test_unexpected_errors_return_generic_500_without_leaking_internals(settings):
    server = create_server(settings, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = server_url(server)
        status, meta, _ = _http(f"{base}/api/meta")
        assert status == 200 and meta["stats"]["active_cards"] == 0
        # 制造数据库异常：删除数据表（WAL 模式下不应删除仍被连接使用的数据库文件）
        raw = sqlite3.connect(str(settings.db_path))
        raw.execute("DROP TABLE classes")
        raw.commit()
        raw.close()
        status, body, headers = _http(f"{base}/api/meta")
        assert status == 500
        assert body == {"error": "服务器内部错误，请查看启动终端中的错误日志"}
        assert "sqlite" not in json.dumps(body).lower() and "no such table" not in json.dumps(body).lower()
        assert str(settings.home) not in json.dumps(body)
        assert headers.get("Connection") == "close" or headers.get("connection") == "close"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
