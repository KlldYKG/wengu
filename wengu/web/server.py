"""本地校对 Web 服务（仅标准库 http.server，默认绑定 127.0.0.1，零外发）。

API 一览（全部返回 JSON，错误为 {"error": "..."}）：
  GET  /api/meta                    班级、学生、知识点树、错因与统计
  GET  /api/drafts?status=pending   待校对队列
  GET  /api/drafts/{id}/image       切题后的题块 PNG
  POST /api/drafts/{id}/confirm     人工校对确认 → 创建错题卡片
  POST /api/drafts/{id}/reject      忽略草稿
  POST /api/drafts/{id}/undo        撤销该草稿的确认（恢复待校对并删除未使用的卡片）
  POST /api/drafts/undo-last        撤销最近一次确认
  GET  /api/cards?class_id=&scope=&student_id=   卡片 + 调度摘要
  POST /api/cards/{id}/update       修改卡片内容、知识点或归属
  GET  /api/queue?class_id=&as_of=  到期队列（只读）
  GET  /api/papers?class_id=        已生成试卷记录
  POST /api/reviews/batch           批量录入“答对/答错”，返回 outcomes 与 batch_id
  POST /api/reviews/undo-last       撤销最近一次批量录入提交
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ..cards.repository import (
    count_drafts,
    get_draft,
    get_last_confirmed_draft,
    list_cards_with_schedule,
    list_classes,
    list_drafts,
    list_papers,
    list_students,
    update_card,
)
from ..cards.service import confirm_draft, reject_draft, undo_confirm_draft, undo_last_confirm
from ..cards.tags import list_knowledge_points
from ..config import Settings
from ..db import connect, init_db, today_iso
from ..models import CAUSE_DESCRIPTIONS, Cause, DraftStatus
from ..pipeline.intake import resolve_crop_path
from ..scheduler.service import due_queue, get_last_review_batch, grade_batch, undo_last_grade_batch

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_BODY_BYTES = 1_000_000
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)

_STATIC_ROUTES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
}

_DRAFT_IMAGE_RE = re.compile(r"^/api/drafts/(\d+)/image$")
_DRAFT_CONFIRM_RE = re.compile(r"^/api/drafts/(\d+)/confirm$")
_DRAFT_REJECT_RE = re.compile(r"^/api/drafts/(\d+)/reject$")
_DRAFT_UNDO_RE = re.compile(r"^/api/drafts/(\d+)/undo$")
_CARD_UPDATE_RE = re.compile(r"^/api/cards/(\d+)/update$")


class HTTPRequestError(Exception):
    """带 HTTP 状态码的请求级错误（403 来源校验、415 媒体类型校验等）。"""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class WenGuHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler,
        *,
        settings: Settings,
        enforce_loopback_host: bool = True,
    ) -> None:
        super().__init__(server_address, handler)
        self.settings = settings
        # 绑定回环地址时校验 Host 头，防止 DNS Rebinding 绕过本机来源限制；显式放开远程访问时不做此限制
        self.enforce_loopback_host = enforce_loopback_host


def _int_param(query: dict[str, list[str]], name: str, default: int | None = None) -> int | None:
    raw = query.get(name, [None])[0]
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"参数 {name} 必须是整数") from exc


def _serialize_draft(draft) -> dict:
    return {
        "id": draft.id,
        "batch_id": draft.batch_id,
        "class_id": draft.class_id,
        "region_index": draft.region_index,
        "ocr_text": draft.ocr_text,
        "ocr_confidence": draft.ocr_confidence,
        "engine": draft.engine,
        "status": draft.status.value,
        "created_at": draft.created_at,
        "image_url": f"/api/drafts/{draft.id}/image",
    }


class WenGuRequestHandler(BaseHTTPRequestHandler):
    server_version = "WenGu/0.1"
    protocol_version = "HTTP/1.1"

    # ---- 基础响应工具 ----
    def log_message(self, format: str, *args) -> None:  # noqa: A002 (BaseHTTPRequestHandler API)
        return  # 保持本机终端安静；需要排障时可改为写 stderr

    def _send_bytes(self, status: int, payload: bytes, content_type: str, *, cache: str = "no-store") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        if getattr(self, "close_connection", False):
            self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, status: int, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, data, "application/json; charset=utf-8")

    def _check_host(self) -> None:
        """仅当绑定本机回环地址时：要求 Host 头也属于回环主机名（防 DNS Rebinding / 跨站访问）。"""
        if not getattr(self.server, "enforce_loopback_host", True):
            return
        raw_host = (self.headers.get("Host") or "").strip().lower()
        if not raw_host:
            raise HTTPRequestError(403, "缺少 Host 请求头")
        if raw_host.startswith("["):
            hostname = raw_host[1:].split("]", 1)[0]
        elif raw_host.count(":") == 1:
            hostname = raw_host.rsplit(":", 1)[0]
        else:
            hostname = raw_host
        if hostname not in LOOPBACK_HOSTS:
            raise HTTPRequestError(403, "仅允许通过本机回环地址访问温故校对台")

    def _read_json(self) -> dict:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise ValueError("请求缺少 Content-Length")
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise ValueError("Content-Length 非法") from exc
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError("请求体过大或长度非法")
        if length == 0:
            return {}
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise HTTPRequestError(415, "请求体必须使用 Content-Type: application/json")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("请求体不是合法的 UTF-8 JSON") from exc
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def _handle_error(self, exc: Exception) -> None:
        if isinstance(exc, HTTPRequestError):
            status, message = exc.status, exc.message
        elif isinstance(exc, ValueError):
            status, message = 400, str(exc)
        elif isinstance(exc, FileNotFoundError):
            status, message = 404, str(exc)
        else:
            # 未预期异常只写服务端终端，响应不暴露路径/SQL 等内部细节
            status, message = 500, "服务器内部错误，请查看启动终端中的错误日志"
            print(f"[wengu web] 未处理异常：{type(exc).__name__}: {exc}", file=sys.stderr)
            traceback.print_exc()
        # 错误路径可能尚未读完请求体，关闭连接避免残留字节干扰后续请求（keep-alive 污染）
        self.close_connection = True
        path = urlsplit(self.path).path
        if path.startswith("/api/"):
            self._send_json(status, {"error": message})
        else:
            self._send_bytes(status, message.encode("utf-8"), "text/plain; charset=utf-8")

    def _open_db(self):
        return connect(self.server.settings.db_path)

    # ---- GET ----
    def do_GET(self) -> None:  # noqa: N802
        try:
            self._handle_get()
        except Exception as exc:  # noqa: BLE001 - 统一转为 HTTP 错误响应
            self._handle_error(exc)

    def _handle_get(self) -> None:
        self._check_host()
        parts = urlsplit(self.path)
        path = parts.path
        query = parse_qs(parts.query)

        if path == "/favicon.ico":
            self._send_bytes(204, b"", "image/x-icon")
            return
        if path in _STATIC_ROUTES:
            filename, content_type = _STATIC_ROUTES[path]
            file_path = STATIC_DIR / filename
            if not file_path.exists():
                raise FileNotFoundError(f"缺少静态资源：{filename}")
            # 本地小文件不做强缓存：升级后浏览器立即拿到新版 JS/CSS，避免旧脚本与新 API 不匹配
            self._send_bytes(200, file_path.read_bytes(), content_type, cache="no-cache")
            return

        image_match = _DRAFT_IMAGE_RE.match(path)
        if image_match:
            self._serve_draft_image(int(image_match.group(1)))
            return

        if not path.startswith("/api/"):
            raise FileNotFoundError("页面不存在")

        conn = self._open_db()
        try:
            if path == "/api/meta":
                self._send_json(200, self._api_meta(conn))
            elif path == "/api/drafts":
                status = query.get("status", ["pending"])[0] or "pending"
                if status not in {s.value for s in DraftStatus}:
                    raise ValueError("status 只能是 pending / confirmed / rejected")
                class_id = _int_param(query, "class_id")
                drafts = list_drafts(conn, status=status, class_id=class_id)
                self._send_json(
                    200,
                    {
                        "drafts": [_serialize_draft(d) for d in drafts],
                        "pending_count": count_drafts(conn, DraftStatus.PENDING),
                    },
                )
            elif path == "/api/cards":
                class_id = _int_param(query, "class_id")
                scope = query.get("scope", [None])[0] or None
                if scope not in (None, "common", "personal"):
                    raise ValueError("scope 只能是 common 或 personal")
                student_id = _int_param(query, "student_id")
                cards = list_cards_with_schedule(
                    conn, class_id=class_id, scope=scope, student_id=student_id, status="active"
                )
                self._send_json(200, {"cards": cards})
            elif path == "/api/queue":
                class_id = _int_param(query, "class_id")
                if class_id is None:
                    raise ValueError("缺少参数 class_id")
                as_of = query.get("as_of", [today_iso()])[0] or today_iso()
                scope = query.get("scope", [None])[0] or None
                student_id = _int_param(query, "student_id")
                items = due_queue(conn, class_id=class_id, as_of=as_of, scope=scope, student_id=student_id)
                self._send_json(
                    200,
                    {
                        "as_of": as_of,
                        "items": [
                            {
                                "card_id": item.card.id,
                                "stem": item.card.stem,
                                "due_date": item.state.due_date,
                                "overdue_days": item.overdue_days,
                                "priority": item.priority,
                                "mastered": item.state.mastered,
                                "mastery": item.card.mastery,
                                "scope": item.card.scope,
                                "student_id": item.card.student_id,
                                "cause": item.card.cause.value,
                            }
                            for item in items
                        ],
                    },
                )
            elif path == "/api/papers":
                class_id = _int_param(query, "class_id")
                papers = list_papers(conn, class_id=class_id)
                self._send_json(
                    200,
                    {
                        "papers": [
                            {
                                "id": p.id,
                                "class_id": p.class_id,
                                "kind": p.kind.value,
                                "student_id": p.student_id,
                                "title": p.title,
                                "paper_date": p.paper_date,
                                "question_count": p.question_count,
                                "pdf_path": p.pdf_path,
                            }
                            for p in papers
                        ]
                    },
                )
            else:
                self._send_json(404, {"error": "接口不存在"})
        finally:
            conn.close()

    def _serve_draft_image(self, draft_id: int) -> None:
        conn = self._open_db()
        try:
            draft = get_draft(conn, draft_id)
        finally:
            conn.close()
        crop_path = resolve_crop_path(self.server.settings, draft.crop_path)
        if not crop_path.exists():
            raise FileNotFoundError("切题裁切图不存在（可能已被移动或清理）")
        self._send_bytes(200, crop_path.read_bytes(), "image/png")

    def _api_meta(self, conn) -> dict:
        classes = []
        for classroom in list_classes(conn):
            classes.append(
                {
                    "id": classroom.id,
                    "name": classroom.name,
                    "grade": classroom.grade,
                    "students": [
                        {"id": s.id, "name": s.name, "student_no": s.student_no}
                        for s in list_students(conn, classroom.id)
                    ],
                }
            )
        points = [
            {"id": p.id, "name": p.name, "path": p.path, "parent_id": p.parent_id, "depth": p.depth}
            for p in list_knowledge_points(conn)
        ]
        causes = [
            {"value": cause.value, "label": cause.label, "description": CAUSE_DESCRIPTIONS[cause.value]}
            for cause in Cause
        ]
        active_cards = conn.execute("SELECT COUNT(*) AS c FROM cards WHERE status = 'active'").fetchone()["c"]
        paper_count = conn.execute("SELECT COUNT(*) AS c FROM papers").fetchone()["c"]
        last = get_last_confirmed_draft(conn)
        last_confirmed = (
            {"draft_id": last.id, "card_id": int(last.confirmed_card_id)}
            if last is not None and last.confirmed_card_id is not None
            else None
        )
        return {
            "classes": classes,
            "knowledge_points": points,
            "causes": causes,
            "stats": {
                "pending_drafts": count_drafts(conn, DraftStatus.PENDING),
                "active_cards": int(active_cards),
                "papers": int(paper_count),
                "last_confirmed": last_confirmed,
                "last_review_batch": get_last_review_batch(conn),
            },
        }

    # ---- POST ----
    def do_POST(self) -> None:  # noqa: N802
        try:
            self._handle_post()
        except Exception as exc:  # noqa: BLE001
            self._handle_error(exc)

    def _handle_post(self) -> None:
        self._check_host()
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            raise FileNotFoundError("接口不存在")
        confirm_match = _DRAFT_CONFIRM_RE.match(path)
        reject_match = _DRAFT_REJECT_RE.match(path)
        undo_match = _DRAFT_UNDO_RE.match(path)
        update_match = _CARD_UPDATE_RE.match(path)
        body = self._read_json()
        conn = self._open_db()
        try:
            if confirm_match:
                draft_id = int(confirm_match.group(1))
                self._post_confirm(conn, draft_id, body)
            elif reject_match:
                draft_id = int(reject_match.group(1))
                reject_draft(conn, draft_id)
                self._send_json(
                    200,
                    {"ok": True, "draft_id": draft_id, "pending_remaining": count_drafts(conn, DraftStatus.PENDING)},
                )
            elif undo_match:
                draft_id = int(undo_match.group(1))
                card_id = undo_confirm_draft(conn, draft_id)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "draft_id": draft_id,
                        "card_id": card_id,
                        "pending_remaining": count_drafts(conn, DraftStatus.PENDING),
                    },
                )
            elif path == "/api/drafts/undo-last":
                raw_class = body.get("class_id")
                class_id = None
                if raw_class not in (None, ""):
                    try:
                        class_id = int(raw_class)
                    except (TypeError, ValueError) as exc:
                        raise ValueError("class_id 必须是整数或 null") from exc
                draft_id, card_id = undo_last_confirm(conn, class_id=class_id)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "draft_id": draft_id,
                        "card_id": card_id,
                        "pending_remaining": count_drafts(conn, DraftStatus.PENDING),
                    },
                )
            elif update_match:
                self._post_card_update(conn, int(update_match.group(1)), body)
            elif path == "/api/reviews/batch":
                self._post_reviews_batch(conn, body)
            elif path == "/api/reviews/undo-last":
                result = undo_last_grade_batch(conn)
                self._send_json(200, {"ok": True, **result.to_dict()})
            else:
                self._send_json(404, {"error": "接口不存在"})
        finally:
            conn.close()

    def _post_confirm(self, conn, draft_id: int, body: dict) -> None:
        raw_point_ids = body.get("knowledge_point_ids", [])
        if raw_point_ids is None:
            raw_point_ids = []
        if not isinstance(raw_point_ids, list):
            raise ValueError("knowledge_point_ids 必须是数组")
        point_ids: list[int] = []
        for raw in raw_point_ids:
            try:
                point_ids.append(int(raw))
            except (TypeError, ValueError) as exc:
                raise ValueError("knowledge_point_ids 只能包含整数") from exc
        try:
            difficulty = int(body.get("difficulty", 3))
        except (TypeError, ValueError) as exc:
            raise ValueError("difficulty 必须是 1~5 的整数") from exc
        raw_student = body.get("student_id")
        if raw_student in (None, ""):
            student_id = None
        else:
            try:
                student_id = int(raw_student)
            except (TypeError, ValueError) as exc:
                raise ValueError("student_id 必须是整数或 null") from exc
        stem = body.get("stem")
        if not isinstance(stem, str):
            raise ValueError("stem 必须是字符串")
        answer = body.get("answer", "")
        analysis = body.get("analysis", "")
        if not isinstance(answer, str) or not isinstance(analysis, str):
            raise ValueError("answer 与 analysis 必须是字符串")
        cause = body.get("cause")
        if not cause:
            raise ValueError("请选择错因 cause")
        reviewed_on = body.get("reviewed_on") or None
        card_id = confirm_draft(
            conn,
            draft_id,
            stem=stem,
            answer=answer,
            analysis=analysis,
            cause=cause,
            knowledge_point_ids=point_ids,
            difficulty=difficulty,
            student_id=student_id,
            reviewed_on=reviewed_on,
        )
        self._send_json(
            200,
            {
                "ok": True,
                "card_id": card_id,
                "draft_id": draft_id,
                "pending_remaining": count_drafts(conn, DraftStatus.PENDING),
            },
        )

    def _post_card_update(self, conn, card_id: int, body: dict) -> None:
        changes: dict[str, object] = {}
        if "stem" in body:
            if not isinstance(body["stem"], str):
                raise ValueError("stem 必须是字符串")
            changes["stem"] = body["stem"]
        for field in ("answer", "analysis"):
            if field in body:
                if not isinstance(body[field], str):
                    raise ValueError(f"{field} 必须是字符串")
                changes[field] = body[field]
        if "cause" in body:
            if not body["cause"]:
                raise ValueError("请选择错因 cause")
            changes["cause"] = body["cause"]
        if "difficulty" in body:
            try:
                changes["difficulty"] = int(body["difficulty"])
            except (TypeError, ValueError) as exc:
                raise ValueError("difficulty 必须是 1~5 的整数") from exc
        if "knowledge_point_ids" in body:
            raw_point_ids = body["knowledge_point_ids"]
            if raw_point_ids is None:
                raw_point_ids = []
            if not isinstance(raw_point_ids, list):
                raise ValueError("knowledge_point_ids 必须是数组")
            point_ids: list[int] = []
            for raw in raw_point_ids:
                try:
                    point_ids.append(int(raw))
                except (TypeError, ValueError) as exc:
                    raise ValueError("knowledge_point_ids 只能包含整数") from exc
            changes["knowledge_point_ids"] = point_ids
        if "student_id" in body:
            raw_student = body["student_id"]
            if raw_student in (None, ""):
                changes["student_id"] = None
            else:
                try:
                    changes["student_id"] = int(raw_student)
                except (TypeError, ValueError) as exc:
                    raise ValueError("student_id 必须是整数或 null") from exc
        if not changes:
            raise ValueError("没有可更新的字段")
        with conn:
            update_card(conn, card_id, **changes)
        self._send_json(200, {"ok": True, "card_id": card_id})

    def _post_reviews_batch(self, conn, body: dict) -> None:
        reviewed_on = body.get("reviewed_on")
        if not reviewed_on:
            raise ValueError("请提供复习日期 reviewed_on（YYYY-MM-DD）")
        raw_entries = body.get("entries")
        if not isinstance(raw_entries, list) or not raw_entries:
            raise ValueError("entries 必须是非空数组，元素形如 {\"card_id\": 1, \"grade\": \"correct\"}")
        entries: list[tuple[int, str]] = []
        for raw in raw_entries:
            if not isinstance(raw, dict):
                raise ValueError("entries 的元素必须是对象")
            try:
                card_id = int(raw.get("card_id"))
            except (TypeError, ValueError) as exc:
                raise ValueError("entries 中的 card_id 必须是整数") from exc
            grade = raw.get("grade")
            if grade not in ("correct", "incorrect"):
                raise ValueError("grade 只能是 correct 或 incorrect")
            entries.append((card_id, grade))
        paper_id_raw = body.get("paper_id")
        paper_id = None
        if paper_id_raw not in (None, ""):
            try:
                paper_id = int(paper_id_raw)
            except (TypeError, ValueError) as exc:
                raise ValueError("paper_id 必须是整数或 null") from exc
        outcomes = grade_batch(conn, entries, reviewed_on, paper_id=paper_id)
        batch = get_last_review_batch(conn)
        self._send_json(
            200,
            {
                "ok": True,
                "outcomes": [o.to_dict() for o in outcomes],
                "batch_id": batch["id"] if batch is not None else None,
            },
        )


def create_server(settings: Settings, *, host: str = "127.0.0.1", port: int = 8765) -> WenGuHTTPServer:
    """创建（但不启动）本地 Web 服务；仅允许绑定回环地址。"""
    if host not in LOOPBACK_HOSTS and os.environ.get("WENGU_WEB_ALLOW_REMOTE") != "1":
        raise ValueError(
            "为保护学生数据，Web 界面只允许绑定本机回环地址（127.0.0.1）。"
            "如确需局域网访问，请设置环境变量 WENGU_WEB_ALLOW_REMOTE=1 并自行评估风险。"
        )
    settings.ensure_dirs()
    conn = connect(settings.db_path)
    try:
        init_db(conn)
    finally:
        conn.close()
    server = WenGuHTTPServer(
        (host, int(port)),
        WenGuRequestHandler,
        settings=settings,
        enforce_loopback_host=host in LOOPBACK_HOSTS,
    )
    return server


def server_url(server: WenGuHTTPServer) -> str:
    address = server.server_address
    host = str(address[0])
    port = int(address[1])
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}"


def serve(settings: Settings, *, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None:
    server = create_server(settings, host=host, port=port)
    url = server_url(server)
    print(f"温故 WenGu 本地校对台已启动：{url}")
    print("仅监听本机回环地址；按 Ctrl+C 停止。学生数据只保存在：", settings.db_path)
    if open_browser and os.environ.get("WENGU_NO_BROWSER") != "1":
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止本地服务。")
    finally:
        server.server_close()


__all__ = ["HTTPRequestError", "WenGuHTTPServer", "create_server", "serve", "server_url"]
