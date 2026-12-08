"""Local HTTP Server (REST JSON API + SSE Stream + Static Frontend) for DKMH Flash TDTU.

Supports Multi-User Per-Session Isolation:
  - Each browser/user gets an isolated in-memory session identified by an HttpOnly cookie (dkmh_sid).
  - No student credentials or passwords are ever persisted to disk.
  - Idle sessions are automatically purged from RAM after `session_ttl_seconds` (default 15 minutes).
  - Optional `auto_logout_on_complete` wipes auth tokens immediately after registration finishes.
"""

from __future__ import annotations

import http.cookies
import json
import mimetypes
import os
import queue
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Tuple

from backend.adapters.base import PortalAdapter
from backend.adapters.tdtu_live import TDTULiveAdapter, fetch_tdtu_announcements
from backend.adapters.tdtu_sandbox import TDTUSandboxAdapter
from backend.models import SchedulePreferences, TDTU_DAYS, TDTU_SHIFTS
from backend.runner import AutoRegRunner
from backend.scheduler import find_optimal_schedules


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND_DIR = os.path.join(PROJECT_ROOT, "frontend")
SESSION_COOKIE_NAME = "dkmh_sid"


class AppState:
    """Isolated per-user session state holding adapters and auto-registration runner."""

    def __init__(self) -> None:
        self.sandbox = TDTUSandboxAdapter()
        self.live = TDTULiveAdapter()
        self.active_mode: str = "sandbox"
        self.runner = AutoRegRunner()
        self.last_active: float = time.time()

    def touch(self) -> None:
        self.last_active = time.time()

    @property
    def adapter(self) -> PortalAdapter:
        return self.sandbox if self.active_mode == "sandbox" else self.live

    def set_mode(self, mode: str) -> None:
        if mode not in ("sandbox", "live"):
            raise ValueError("Chế độ phải là 'sandbox' hoặc 'live'.")
        if self.runner.is_running():
            self.runner.stop()
        self.active_mode = mode

    def wipe_auth(self) -> None:
        """Clear all authentication/session credentials from RAM (courses registered on TDTU stay intact)."""
        if self.runner.is_running():
            self.runner.stop()
        self.live.logout()
        self.sandbox.logout()


class SessionManager:
    """Thread-safe in-memory per-user session store with automatic idle cleanup and cap."""

    def __init__(self, session_ttl_seconds: int = 900, max_sessions: int = 50) -> None:
        self._lock = threading.RLock()
        self._sessions: Dict[str, AppState] = {}
        self._ttl = max(60, int(session_ttl_seconds))
        self._max_sessions = max(5, int(max_sessions))

    def get_or_create(self, sid: Optional[str]) -> Tuple[str, AppState, bool]:
        """Return (sid, AppState, is_new). Cleans up expired idle sessions opportunistically."""
        now = time.time()
        with self._lock:
            self._purge_expired_locked(now)
            if sid and sid in self._sessions:
                st = self._sessions[sid]
                st.touch()
                return sid, st, False
            # Evict oldest idle session if at capacity
            if len(self._sessions) >= self._max_sessions:
                idle_sids = sorted(
                    (s for s, st in self._sessions.items() if not st.runner.is_running()),
                    key=lambda s: self._sessions[s].last_active,
                )
                if idle_sids:
                    evicted = self._sessions.pop(idle_sids[0], None)
                    if evicted:
                        evicted.wipe_auth()
            new_sid = secrets.token_urlsafe(24)
            st = AppState()
            self._sessions[new_sid] = st
            return new_sid, st, True

    def destroy(self, sid: Optional[str]) -> None:
        if not sid:
            return
        with self._lock:
            st = self._sessions.pop(sid, None)
            if st:
                st.wipe_auth()

    def active_count(self) -> int:
        with self._lock:
            self._purge_expired_locked(time.time())
            return len(self._sessions)

    def _purge_expired_locked(self, now: float) -> None:
        expired = [
            sid
            for sid, st in self._sessions.items()
            if (now - st.last_active) > self._ttl and not st.runner.is_running()
        ]
        for sid in expired:
            st = self._sessions.pop(sid, None)
            if st:
                st.wipe_auth()


def make_handler(
    session_manager: SessionManager,
    fixed_state: Optional[AppState] = None,
    frontend_dir: str = FRONTEND_DIR,
):
    """Create a request handler bound to SessionManager (or a single fixed AppState for tests)."""

    class AutoRegHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _resolve_session(self) -> Tuple[Optional[str], AppState, bool]:
            if fixed_state is not None:
                fixed_state.touch()
                return None, fixed_state, False
            cookie_header = self.headers.get("Cookie", "")
            sid = None
            if cookie_header:
                jar = http.cookies.SimpleCookie()
                try:
                    jar.load(cookie_header)
                    if SESSION_COOKIE_NAME in jar:
                        sid = jar[SESSION_COOKIE_NAME].value
                except Exception:
                    sid = None
            return session_manager.get_or_create(sid)

        def _write_session_cookie(self, sid: Optional[str], is_new: bool, clear: bool = False) -> None:
            if fixed_state is not None:
                return
            is_https = self.headers.get("X-Forwarded-Proto", "").lower() == "https"
            sec_attr = "; Secure" if is_https else ""
            if clear:
                self.send_header(
                    "Set-Cookie",
                    f"{SESSION_COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax{sec_attr}; Max-Age=0",
                )
            elif sid and is_new:
                self.send_header(
                    "Set-Cookie",
                    f"{SESSION_COOKIE_NAME}={sid}; Path=/; HttpOnly; SameSite=Lax{sec_attr}",
                )

        def _send_json(
            self,
            payload: Any,
            status: int = 200,
            sid: Optional[str] = None,
            is_new: bool = False,
            clear_cookie: bool = False,
        ) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self._write_session_cookie(sid, is_new, clear=clear_cookie)
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _read_json(self) -> Dict:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            try:
                return json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError("Dữ liệu JSON gửi lên không hợp lệ.") from exc

        def _serve_static(self, rel_path: str, sid: Optional[str], is_new: bool) -> None:
            clean = rel_path.lstrip("/") or "index.html"
            full_path = os.path.realpath(os.path.join(frontend_dir, clean))
            root_real = os.path.realpath(frontend_dir)
            if not full_path.startswith(root_real) or not os.path.isfile(full_path):
                self._send_json({"error": "Không tìm thấy tài nguyên."}, status=404, sid=sid, is_new=is_new)
                return

            mime, _ = mimetypes.guess_type(full_path)
            if not mime:
                mime = "application/octet-stream"
            if mime.startswith("text/") or mime in ("application/javascript", "application/json", "image/svg+xml"):
                mime = f"{mime}; charset=utf-8"

            with open(full_path, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self._write_session_cookie(sid, is_new)
            self.end_headers()
            self.wfile.write(data)

        def _handle_sse(self, sid: Optional[str], state: AppState, is_new: bool) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self._write_session_cookie(sid, is_new)
            self.end_headers()

            q = state.runner.subscribe()
            try:
                init_event = {"type": "state", "data": state.runner.get_state()}
                self.wfile.write(f"data: {json.dumps(init_event, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.flush()

                while True:
                    try:
                        event = q.get(timeout=15.0)
                        state.touch()
                        msg = f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")
                        self.wfile.write(msg)
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                state.runner.unsubscribe(q)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            params = urllib.parse.parse_qs(parsed.query)
            sid, state, is_new = self._resolve_session()

            if path == "/api/autoreg/events":
                self._handle_sse(sid, state, is_new)
                return

            try:
                if path == "/api/status":
                    profile = state.adapter.get_profile()
                    self._send_json(
                        {
                            "mode": state.active_mode,
                            "authenticated": profile is not None,
                            "profile": profile.to_dict() if profile else None,
                            "shifts": TDTU_SHIFTS,
                            "days": TDTU_DAYS,
                            "runner": state.runner.get_state(),
                            "multi_user_isolated": fixed_state is None,
                            "sandbox_captcha_enabled": state.sandbox.is_captcha_enabled(),
                        },
                        sid=sid,
                        is_new=is_new,
                    )
                    return

                if path == "/api/courses":
                    query = params.get("q", [""])[0]
                    force = params.get("refresh", ["0"])[0] in ("1", "true", "yes")
                    if state.active_mode == "live":
                        courses = state.live.list_courses(query, force=force)
                    else:
                        courses = state.adapter.list_courses(query)
                    self._send_json(
                        {
                            "courses": [c.to_dict() for c in courses],
                            "synced_at": time.strftime("%H:%M:%S"),
                        },
                        sid=sid,
                        is_new=is_new,
                    )
                    return

                if path == "/api/registered":
                    registered = state.adapter.get_registered()
                    self._send_json(
                        {
                            "registered": [s.to_dict() for s in registered],
                            "total_credits": sum(s.credits for s in registered),
                        },
                        sid=sid,
                        is_new=is_new,
                    )
                    return

                if path == "/api/autoreg/state":
                    self._send_json(state.runner.get_state(), sid=sid, is_new=is_new)
                    return

                if path == "/api/config/live":
                    self._send_json({"config": state.live.get_config()}, sid=sid, is_new=is_new)
                    return

                if path == "/api/study-plan":
                    items = state.live.fetch_study_plan() if state.active_mode == "live" else []
                    self._send_json({"items": items, "mode": state.active_mode}, sid=sid, is_new=is_new)
                    return

                if path == "/api/news":
                    force_refresh = params.get("refresh", ["0"])[0] in ("1", "true", "yes")
                    news = fetch_tdtu_announcements(state.live, force_refresh=force_refresh)
                    self._send_json(news, sid=sid, is_new=is_new)
                    return

                if path == "/api/live/diagnose":
                    diag = state.live.diagnose_live_connection()
                    self._send_json(diag, sid=sid, is_new=is_new)
                    return

                if not path.startswith("/api/"):
                    self._serve_static(path, sid, is_new)
                    return

                self._send_json({"error": "Endpoint không tồn tại."}, status=404, sid=sid, is_new=is_new)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500, sid=sid, is_new=is_new)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            sid, state, is_new = self._resolve_session()

            try:
                body = self._read_json()

                if path == "/api/mode":
                    state.set_mode(str(body.get("mode", "sandbox")))
                    profile = state.adapter.get_profile()
                    self._send_json(
                        {
                            "mode": state.active_mode,
                            "authenticated": profile is not None,
                            "profile": profile.to_dict() if profile else None,
                        },
                        sid=sid,
                        is_new=is_new,
                    )
                    return

                if path == "/api/login":
                    mode = str(body.get("mode", state.active_mode))
                    state.set_mode(mode)
                    if state.active_mode == "live":
                        profile = state.live.login(
                            mssv=str(body.get("mssv", "")),
                            password=str(body.get("password", "")),
                            cookie=str(body.get("cookie", "")),
                            sso_url=str(body.get("sso_url", "")),
                        )
                        self._send_json(
                            {
                                "mode": state.active_mode,
                                "profile": profile.to_dict(),
                                "portal_meta": state.live.get_portal_meta(),
                            },
                            sid=sid,
                            is_new=is_new,
                        )
                    else:
                        profile = state.sandbox.login(
                            mssv=str(body.get("mssv", "")),
                            password=str(body.get("password", "")),
                            cookie=str(body.get("cookie", "")),
                        )
                        self._send_json({"mode": state.active_mode, "profile": profile.to_dict()}, sid=sid, is_new=is_new)
                    return

                if path == "/api/logout":
                    state.wipe_auth()
                    if fixed_state is None:
                        session_manager.destroy(sid)
                    self._send_json({"ok": True}, clear_cookie=(fixed_state is None))
                    return

                if path == "/api/schedule/optimize":
                    course_codes = [str(c) for c in body.get("course_codes", [])]
                    prefs = SchedulePreferences.from_dict(body.get("preferences"))
                    all_courses = state.adapter.list_courses()
                    selected = [c for c in all_courses if c.code in set(course_codes)]
                    existing = state.adapter.get_registered()
                    result = find_optimal_schedules(selected, prefs, existing_registered=existing)
                    self._send_json(
                        {
                            "plans": [p.to_dict() for p in result["plans"]],
                            "warnings": result["warnings"],
                        },
                        sid=sid,
                        is_new=is_new,
                    )
                    return

                if path == "/api/register":
                    section_id = str(body.get("section_id", "")).strip()
                    if not section_id:
                        raise ValueError("Thiếu mã lớp học phần (section_id).")
                    ver = body.get("verification")
                    res = state.adapter.register_section(section_id, verification=ver if isinstance(ver, dict) else None)
                    self._send_json(
                        {
                            "success": res.success,
                            "code": res.code,
                            "message": res.message,
                            "section": res.section.to_dict() if res.section else None,
                            "challenge": res.challenge,
                        },
                        status=200 if res.success else 400,
                        sid=sid,
                        is_new=is_new,
                    )
                    return

                if path == "/api/register-batch":
                    raw_ids = body.get("section_ids") or []
                    section_ids = [str(s).strip() for s in raw_ids if str(s).strip()]
                    if not section_ids:
                        raise ValueError("Chưa chọn nhóm lớp nào để đăng ký.")
                    ver = body.get("verification")
                    ver_dict = ver if isinstance(ver, dict) else None
                    if state.active_mode == "live":
                        out = state.live.register_batch(section_ids, verification=ver_dict)
                    else:
                        reg_ok = []
                        failed = []
                        challenge = None
                        for s_id in section_ids:
                            r = state.adapter.register_section(s_id, verification=ver_dict)
                            if r.code == "VERIFICATION_REQUIRED":
                                challenge = r.challenge
                                break
                            if r.success:
                                reg_ok.append(s_id)
                            else:
                                failed.append({"section_id": s_id, "code": r.code, "message": r.message})
                        out = {
                            "success": len(failed) == 0 and len(reg_ok) > 0 and challenge is None,
                            "needs_verification": challenge is not None,
                            "challenge": challenge,
                            "registered": reg_ok,
                            "failed": failed,
                            "message": f"Đăng ký thành công {len(reg_ok)}/{len(section_ids)} nhóm!"
                            if not failed and challenge is None
                            else (f"Cần xác minh CAPTCHA." if challenge else f"Thành công {len(reg_ok)}/{len(section_ids)} nhóm."),
                        }
                    self._send_json(out, status=200, sid=sid, is_new=is_new)
                    return

                if path == "/api/drop":
                    section_id = str(body.get("section_id", "")).strip()
                    if not section_id:
                        raise ValueError("Thiếu mã lớp học phần (section_id).")
                    res = state.adapter.drop_section(section_id)
                    self._send_json(
                        {
                            "success": res.success,
                            "code": res.code,
                            "message": res.message,
                        },
                        status=200 if res.success else 400,
                        sid=sid,
                        is_new=is_new,
                    )
                    return

                if path == "/api/autoreg/start":
                    section_ids = [str(s) for s in body.get("section_ids", [])]
                    prefs = SchedulePreferences.from_dict(body.get("preferences"))
                    auto_snipe = bool(body.get("auto_snipe", True))
                    retry_interval = float(body.get("retry_interval", 2.0))
                    auto_logout = bool(body.get("auto_logout_on_complete", True))
                    runner_state = state.runner.start(
                        adapter=state.adapter,
                        target_section_ids=section_ids,
                        prefs=prefs,
                        auto_snipe=auto_snipe,
                        retry_interval=retry_interval,
                        auto_logout_on_complete=auto_logout,
                    )
                    self._send_json(runner_state, sid=sid, is_new=is_new)
                    return

                if path == "/api/autoreg/watch":
                    course_codes = [str(c) for c in body.get("course_codes", [])]
                    prefs = SchedulePreferences.from_dict(body.get("preferences"))
                    auto_snipe = bool(body.get("auto_snipe", True))
                    poll_interval = float(body.get("poll_interval", 3.0))
                    auto_logout = bool(body.get("auto_logout_on_complete", True))
                    runner_state = state.runner.start_watch(
                        adapter=state.adapter,
                        course_codes=course_codes,
                        prefs=prefs,
                        auto_snipe=auto_snipe,
                        poll_interval=poll_interval,
                        auto_logout_on_complete=auto_logout,
                    )
                    self._send_json(runner_state, sid=sid, is_new=is_new)
                    return

                if path == "/api/autoreg/verify":
                    runner_state = state.runner.submit_verification(
                        captcha_text=str(body.get("captcha_text", "")),
                        confirm_password=str(body.get("confirm_password", "")),
                    )
                    self._send_json(runner_state, sid=sid, is_new=is_new)
                    return

                if path == "/api/autoreg/stop":
                    state.runner.stop()
                    self._send_json(state.runner.get_state(), sid=sid, is_new=is_new)
                    return

                if path == "/api/sandbox/simulate-drop":
                    section_id: Optional[str] = body.get("section_id")
                    freed = state.sandbox.simulate_seat_drop(section_id)
                    self._send_json({"freed": freed}, sid=sid, is_new=is_new)
                    return

                if path == "/api/sandbox/reset":
                    if state.runner.is_running():
                        state.runner.stop()
                    state.sandbox.reset_sandbox()
                    self._send_json({"ok": True}, sid=sid, is_new=is_new)
                    return

                if path == "/api/sandbox/captcha-mode":
                    enabled = bool(body.get("enabled", False))
                    actual = state.sandbox.set_captcha_enabled(enabled)
                    self._send_json({"enabled": actual}, sid=sid, is_new=is_new)
                    return

                if path == "/api/config/live":
                    updated = state.live.update_config(body)
                    self._send_json({"config": updated}, sid=sid, is_new=is_new)
                    return

                if path == "/api/live/check-portal":
                    snap_dir = os.path.join(PROJECT_ROOT, "snapshots")
                    result = state.live.check_registration_portal(snapshot_dir=snap_dir)
                    self._send_json(result, sid=sid, is_new=is_new)
                    return

                self._send_json({"error": "Endpoint không tồn tại."}, status=404, sid=sid, is_new=is_new)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=400, sid=sid, is_new=is_new)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500, sid=sid, is_new=is_new)

    return AutoRegHandler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    state: Optional[AppState] = None,
    session_ttl_seconds: int = 900,
) -> ThreadingHTTPServer:
    """Create and configure the local ThreadingHTTPServer with per-user session isolation."""
    manager = SessionManager(session_ttl_seconds=session_ttl_seconds)
    handler_cls = make_handler(session_manager=manager, fixed_state=state)
    server = ThreadingHTTPServer((host, port), handler_cls)
    server.daemon_threads = True
    return server
