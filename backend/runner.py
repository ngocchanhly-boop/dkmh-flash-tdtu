"""Background Auto-Registration Runner & Auto-Sniper with SSE event broadcasting."""

from __future__ import annotations

import queue
import threading
import time
from datetime import datetime
from typing import Dict, List, Optional, Set, Tuple

from backend.adapters.base import PortalAdapter
from backend.models import SchedulePreferences, Section
from backend.scheduler import has_conflict, section_matches_preferences


class AutoRegRunner:
    """Executes automatic course registration with fallback & seat-sniping retry."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._verify_event = threading.Event()
        self._verify_payload: Optional[Dict] = None
        self._pending_challenge: Optional[Dict] = None
        self._thread: Optional[threading.Thread] = None
        self._status: str = "idle"  # idle | running | waiting_verification | sniping | completed | stopped
        self._logs: List[Dict] = []
        self._subscribers: List[queue.Queue] = []
        self._results: Dict[str, Dict] = {}
        self._pending_snipe: List[str] = []
        self._attempts: int = 0

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=200)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def _emit(self, event_type: str, data: Dict) -> None:
        payload = {"type": event_type, "data": data, "ts": datetime.now().strftime("%H:%M:%S")}
        with self._lock:
            if event_type == "log":
                self._logs.append(payload)
                if len(self._logs) > 200:
                    self._logs = self._logs[-200:]
            dead: List[queue.Queue] = []
            for q in self._subscribers:
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._subscribers.remove(q)

    def _log(self, level: str, message: str) -> None:
        self._emit("log", {"level": level, "message": message})

    def get_state(self) -> Dict:
        with self._lock:
            return {
                "status": self._status,
                "attempts": self._attempts,
                "pending_snipe": list(self._pending_snipe),
                "pending_challenge": dict(self._pending_challenge) if self._pending_challenge else None,
                "results": dict(self._results),
                "logs": list(self._logs[-80:]),
            }

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def submit_verification(self, captcha_text: str = "", confirm_password: str = "") -> Dict:
        """Supply user-entered CAPTCHA text and/or confirmation password to resume registration."""
        with self._lock:
            self._verify_payload = {
                "captcha_text": (captcha_text or "").strip(),
                "confirm_password": confirm_password or "",
            }
            self._pending_challenge = None
            self._verify_event.set()
            return self.get_state()

    def stop(self) -> None:
        self._stop_event.set()
        self._verify_event.set()
        with self._lock:
            self._pending_challenge = None
            self._verify_payload = None
            if self._status in ("running", "sniping", "waiting_verification", "watching"):
                self._status = "stopped"
        self._log("warn", "Đã nhận lệnh DỪNG khẩn cấp từ người dùng.")
        self._emit("state", self.get_state())

    def start(
        self,
        adapter: PortalAdapter,
        target_section_ids: List[str],
        prefs: SchedulePreferences,
        auto_snipe: bool = True,
        retry_interval: float = 2.0,
        max_snipe_rounds: int = 60,
        auto_logout_on_complete: bool = False,
        on_auto_logout=None,
    ) -> Dict:
        """Start background auto-registration for the chosen section IDs."""
        if not target_section_ids:
            raise ValueError("Danh sách lớp học phần cần đăng ký đang trống.")

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("Tiến trình tự động đăng ký đang chạy. Hãy dừng trước khi chạy đợt mới.")

            # Enforce safe minimum retry interval in Live mode to avoid account lockout
            if adapter.mode == "live":
                retry_interval = max(2.0, float(retry_interval))
            else:
                retry_interval = max(0.05, float(retry_interval))

            self._stop_event.clear()
            self._status = "running"
            self._logs = []
            self._results = {}
            self._pending_snipe = []
            self._attempts = 0

            self._thread = threading.Thread(
                target=self._run_loop,
                args=(
                    adapter,
                    list(target_section_ids),
                    prefs,
                    auto_snipe,
                    retry_interval,
                    max_snipe_rounds,
                    auto_logout_on_complete,
                    on_auto_logout,
                ),
                daemon=True,
                name="tdtu-autoreg-runner",
            )
            self._thread.start()
            return self.get_state()

    def start_watch(
        self,
        adapter: PortalAdapter,
        course_codes: List[str],
        prefs: SchedulePreferences,
        auto_snipe: bool = True,
        poll_interval: float = 3.0,
        max_watch_rounds: int = 300,
        auto_logout_on_complete: bool = True,
    ) -> Dict:
        """Auto-Watch workflow: wait for portal to open -> auto-optimize schedule -> auto-register."""
        cleaned_codes = [c.strip().upper() for c in course_codes if c and c.strip()]
        if not cleaned_codes:
            raise ValueError("Vui lòng nhập hoặc chọn ít nhất 1 mã môn học trước khi bật Tự canh cổng mở.")

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("Tiến trình tự động đang chạy. Hãy bấm Dừng trước khi bắt đầu quy trình mới.")

            if adapter.mode == "live":
                poll_interval = max(3.0, float(poll_interval))
            else:
                poll_interval = max(0.05, float(poll_interval))

            self._stop_event.clear()
            self._status = "watching"
            self._logs = []
            self._results = {}
            self._pending_snipe = []
            self._attempts = 0

            self._thread = threading.Thread(
                target=self._watch_and_register_loop,
                args=(adapter, cleaned_codes, prefs, auto_snipe, poll_interval, max_watch_rounds, auto_logout_on_complete),
                daemon=True,
                name="tdtu-autoreg-watcher",
            )
            self._thread.start()
            return self.get_state()

    def _watch_and_register_loop(
        self,
        adapter: PortalAdapter,
        course_codes: List[str],
        prefs: SchedulePreferences,
        auto_snipe: bool,
        poll_interval: float,
        max_watch_rounds: int,
        auto_logout_on_complete: bool,
    ) -> None:
        from backend.scheduler import find_optimal_schedules

        self._log(
            "info",
            f"Bắt đầu quy trình Tự canh cổng mở (Auto-Watch) cho {len(course_codes)} môn: {', '.join(course_codes)} (kiểm tra mỗi {poll_interval:.1f}s)...",
        )
        self._emit("state", self.get_state())

        courses = []
        for round_idx in range(1, max_watch_rounds + 1):
            if self._stop_event.is_set():
                break

            with self._lock:
                self._attempts += 1

            try:
                # For Live adapter, refresh portal home first to detect when ĐKMH menu opens
                if hasattr(adapter, "check_registration_portal"):
                    check = adapter.check_registration_portal()  # type: ignore[attr-defined]
                    if not check.get("registration_open"):
                        if round_idx == 1 or round_idx % 5 == 0:
                            self._log("info", f"[Canh cổng vòng {round_idx}] Cổng ĐKMH chưa mở — tiếp tục chờ...")
                        if self._stop_event.wait(timeout=poll_interval):
                            break
                        continue

                all_courses = adapter.list_courses()
                selected = [c for c in all_courses if c.code.upper() in set(course_codes)]
                if selected:
                    courses = selected
                    self._log("success", f"Cổng ĐKMH ĐÃ MỞ! Đã tải được {len(courses)}/{len(course_codes)} môn mục tiêu.")
                    break
                if round_idx == 1 or round_idx % 5 == 0:
                    self._log("warn", f"[Canh cổng vòng {round_idx}] Đã truy cập được cổng nhưng chưa thấy mã môn khớp — tiếp tục kiểm tra...")
            except Exception as exc:
                if round_idx == 1 or round_idx % 5 == 0:
                    self._log("info", f"[Canh cổng vòng {round_idx}] {exc}")

            if self._stop_event.wait(timeout=poll_interval):
                break

        if self._stop_event.is_set():
            with self._lock:
                self._status = "stopped"
            self._emit("state", self.get_state())
            return

        if not courses:
            with self._lock:
                self._status = "completed"
            self._log("error", "Hết thời gian canh cổng nhưng chưa tải được danh sách môn mục tiêu.")
            self._emit("state", self.get_state())
            return

        # Step 2: Automatically optimize schedule using student's preferred shifts/days
        self._log("info", "Đang tự động tính toán phương án Thời khóa biểu tối ưu không trùng lịch...")
        existing = adapter.get_registered()
        opt = find_optimal_schedules(courses, prefs, existing_registered=existing)
        plans = opt.get("plans", [])
        if not plans:
            with self._lock:
                self._status = "completed"
            warn_msg = " ".join(opt.get("warnings", [])) or "Không tìm thấy tổ hợp lịch phù hợp với ràng buộc Ca/Thứ."
            self._log("error", f"Không thể tự xếp lịch: {warn_msg}")
            self._emit("state", self.get_state())
            return

        best = plans[0]
        target_ids = [s.section_id for s in best.sections]
        self._log("success", f"Đã chọn phương án tối ưu #1 ({best.summary}): {', '.join(target_ids)}")

        with self._lock:
            self._status = "running"
        self._emit("state", self.get_state())

        # Step 3: Run the standard registration + human-in-the-loop CAPTCHA + snipe + auto-logout flow
        self._run_loop(
            adapter=adapter,
            target_section_ids=target_ids,
            prefs=prefs,
            auto_snipe=auto_snipe,
            retry_interval=max(2.0, poll_interval) if adapter.mode == "live" else 0.1,
            max_snipe_rounds=60,
            auto_logout_on_complete=auto_logout_on_complete,
        )

    def _find_fallback(
        self,
        adapter: PortalAdapter,
        course_code: str,
        failed_section_id: str,
        prefs: SchedulePreferences,
    ) -> Optional[Section]:
        """Find an open, conflict-free alternative section for the same course."""
        try:
            courses = adapter.list_courses(course_code)
            registered = adapter.get_registered()
        except Exception:
            return None

        occupied: Set[Tuple[int, int]] = set()
        for reg in registered:
            occupied.update(reg.slot_keys())

        fallback_prefs = SchedulePreferences(
            allowed_shifts=prefs.allowed_shifts,
            preferred_shifts=prefs.preferred_shifts,
            allowed_days=prefs.allowed_days,
            avoid_days=prefs.avoid_days,
            strategy=prefs.strategy,
            include_full_for_snipe=False,
        )

        candidates: List[Section] = []
        for c in courses:
            if c.code != course_code:
                continue
            for sec in c.sections:
                if sec.section_id == failed_section_id:
                    continue
                if section_matches_preferences(sec, fallback_prefs) and not has_conflict(sec, occupied):
                    candidates.append(sec)

        if not candidates:
            return None
        candidates.sort(key=lambda s: -s.remaining)
        return candidates[0]

    def _register_with_verification(self, adapter: PortalAdapter, sid: str):
        """Attempt registration; if portal demands CAPTCHA/password, pause cleanly and wait for user input."""
        res = adapter.register_section(sid)
        if res.code != "VERIFICATION_REQUIRED" or self._stop_event.is_set():
            return res

        with self._lock:
            prev_status = self._status
            self._status = "waiting_verification"
            self._verify_event.clear()
            self._verify_payload = None
            self._pending_challenge = res.challenge or {"section_id": sid, "needs_captcha": True, "needs_password": False}

        self._log("warn", f"Cổng TDTU yêu cầu xác nhận CAPTCHA/Mật khẩu cho lớp {sid}. Đang chờ bạn nhập trên màn hình...")
        self._emit("verification_required", self._pending_challenge)
        self._emit("state", self.get_state())

        # Wait up to 120 seconds for user verification (interruptible by stop)
        got_input = self._verify_event.wait(timeout=120.0)
        with self._lock:
            payload = self._verify_payload
            self._verify_payload = None
            self._pending_challenge = None
            if not self._stop_event.is_set():
                self._status = prev_status

        if self._stop_event.is_set() or not got_input or not payload:
            return res

        self._log("info", f"Đã nhận mã xác nhận — đang gửi lại lệnh đăng ký lớp {sid}...")
        self._emit("state", self.get_state())
        return adapter.register_section(sid, verification=payload)

    def _run_loop(
        self,
        adapter: PortalAdapter,
        target_section_ids: List[str],
        prefs: SchedulePreferences,
        auto_snipe: bool,
        retry_interval: float,
        max_snipe_rounds: int,
        auto_logout_on_complete: bool = False,
        on_auto_logout=None,
    ) -> None:
        self._log("info", f"Bắt đầu tự động đăng ký {len(target_section_ids)} lớp học phần ({adapter.mode.upper()})...")
        self._emit("state", self.get_state())

        snipe_queue: List[str] = []

        # Pass 1: Attempt direct registration + automatic fallback if full
        for sid in target_section_ids:
            if self._stop_event.is_set():
                break

            with self._lock:
                self._attempts += 1

            self._log("info", f"Đang gửi lệnh đăng ký lớp {sid}...")
            res = self._register_with_verification(adapter, sid)

            if res.success:
                with self._lock:
                    self._results[sid] = {"status": "registered", "message": res.message}
                self._log("success", res.message)
                self._emit("state", self.get_state())
                continue

            if res.code == "ALREADY_REGISTERED":
                with self._lock:
                    self._results[sid] = {"status": "registered", "message": res.message}
                self._log("info", res.message)
                self._emit("state", self.get_state())
                continue

            if res.code == "FULL":
                self._log("warn", f"{res.message} Đang tìm nhóm dự phòng khớp Ca/Thứ...")
                course_code = res.section.course_code if res.section else sid.split("-")[0]
                fallback = self._find_fallback(adapter, course_code, sid, prefs)
                if fallback:
                    self._log("info", f"Tìm thấy nhóm dự phòng {fallback.section_id} (còn {fallback.remaining} chỗ). Đang đăng ký...")
                    fb_res = adapter.register_section(fallback.section_id)
                    if fb_res.success:
                        with self._lock:
                            self._results[sid] = {
                                "status": "registered",
                                "message": f"Đã chuyển sang nhóm dự phòng: {fb_res.message}",
                                "actual_section_id": fallback.section_id,
                            }
                        self._log("success", f"Fallback thành công: {fb_res.message}")
                        self._emit("state", self.get_state())
                        continue

                if auto_snipe:
                    snipe_queue.append(sid)
                    with self._lock:
                        self._results[sid] = {"status": "sniping", "message": "Đang chờ săn chỗ trống..."}
                        self._pending_snipe = list(snipe_queue)
                    self._log("warn", f"Chưa có nhóm dự phòng. Đưa {sid} vào hàng đợi Săn chỗ (Auto-Sniper).")
                else:
                    with self._lock:
                        self._results[sid] = {"status": "failed", "message": res.message}
                    self._log("error", f"Thất bại {sid}: {res.message}")
                self._emit("state", self.get_state())
                continue

            with self._lock:
                self._results[sid] = {"status": "failed", "message": res.message}
            self._log("error", f"Không thể đăng ký {sid}: {res.message}")
            self._emit("state", self.get_state())

        # Pass 2: Auto-Sniper retry loop for full sections
        if snipe_queue and auto_snipe and not self._stop_event.is_set():
            with self._lock:
                self._status = "sniping"
            self._log(
                "info",
                f"Kích hoạt Auto-Sniper cho {len(snipe_queue)} lớp đầy (kiểm tra mỗi {retry_interval:.1f}s)...",
            )
            self._emit("state", self.get_state())

            for round_idx in range(1, max_snipe_rounds + 1):
                if self._stop_event.is_set() or not snipe_queue:
                    break

                # Interruptible sleep
                if self._stop_event.wait(timeout=retry_interval):
                    break

                remaining_queue: List[str] = []
                for sid in snipe_queue:
                    if self._stop_event.is_set():
                        remaining_queue.append(sid)
                        continue
                    with self._lock:
                        self._attempts += 1
                    res = adapter.register_section(sid)
                    if res.success or res.code == "ALREADY_REGISTERED":
                        with self._lock:
                            self._results[sid] = {"status": "registered", "message": res.message}
                        self._log("success", f"[Săn chỗ vòng {round_idx}] {res.message}")
                    else:
                        remaining_queue.append(sid)
                        if round_idx % 3 == 1:
                            self._log("info", f"[Săn chỗ vòng {round_idx}] {sid} vẫn đầy — tiếp tục canh...")

                snipe_queue = remaining_queue
                with self._lock:
                    self._pending_snipe = list(snipe_queue)
                self._emit("state", self.get_state())

        with self._lock:
            if self._stop_event.is_set():
                self._status = "stopped"
            else:
                self._status = "completed"
                if snipe_queue:
                    for sid in snipe_queue:
                        self._results[sid] = {
                            "status": "failed",
                            "message": "Hết số vòng săn chỗ nhưng lớp vẫn đầy.",
                        }
                    self._pending_snipe = []
        self._log("info", "Hoàn tất phiên tự động đăng ký.")
        self._emit("state", self.get_state())

        if auto_logout_on_complete and not self._stop_event.is_set():
            with self._lock:
                all_succeeded = bool(self._results) and all(
                    r.get("status") == "registered" for r in self._results.values()
                )
            if all_succeeded:
                self._log(
                    "warn",
                    "Tất cả môn đã đăng ký thành công! Tự động đăng xuất và xóa sạch dữ liệu đăng nhập khỏi bộ nhớ (môn đã ĐK trên trường vẫn giữ nguyên).",
                )
                adapter.logout()
                if callable(on_auto_logout):
                    try:
                        on_auto_logout()
                    except Exception:
                        pass
                self._emit("auto_logout", {"message": "Đã hoàn tất đăng ký tất cả môn và tự động đăng xuất an toàn!"})
            else:
                self._log(
                    "warn",
                    "Có môn chưa đăng ký được nên tạm GIỮ phiên đăng nhập để bạn chỉnh Ca/Thứ và thử lại.",
                )
