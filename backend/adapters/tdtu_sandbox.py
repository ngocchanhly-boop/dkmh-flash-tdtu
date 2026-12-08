"""TDTU Sandbox Adapter — realistic local simulator of Ton Duc Thang University portal.

Provides 12 authentic TDTU courses across multiple Nhóm/Tổ (Ca 1–5, buildings A/B/C/E/F/M),
including full classes and a seat-drop simulator to test Auto-Sniper end-to-end.
"""

from __future__ import annotations

import copy
import threading
from typing import Dict, List, Optional

from backend.adapters.base import PortalAdapter, RegistrationResult
from backend.models import Course, Section, StudentProfile, TimeSlot
from backend.sandbox_captcha import SandboxChallengeStore


def _build_initial_catalog() -> List[Course]:
    """Construct realistic TDTU course catalog with LT + TH groups across Ca 1-5."""

    def sec(
        code: str,
        name: str,
        credits: int,
        group: str,
        lab: Optional[str],
        lecturer: str,
        cap: int,
        enrolled: int,
        slots: List[tuple[int, int, str, str]],
    ) -> Section:
        sid = f"{code}-N{group}" + (f"-T{lab}" if lab else "")
        return Section(
            section_id=sid,
            course_code=code,
            course_name=name,
            credits=credits,
            group_id=group,
            lab_id=lab,
            lecturer=lecturer,
            capacity=cap,
            enrolled=enrolled,
            slots=[TimeSlot(day=d, shift=s, room=r, kind=k) for d, s, r, k in slots],
        )

    return [
        Course(
            code="502045",
            name="Cấu trúc dữ liệu và giải thuật 1",
            credits=4,
            faculty="Công nghệ thông tin",
            has_lab=True,
            sections=[
                sec("502045", "Cấu trúc dữ liệu và giải thuật 1", 4, "01", "1", "TS. Nguyễn Minh Đạo", 40, 35,
                    [(2, 1, "C402", "LT"), (4, 2, "C501-PM", "TH")]),
                sec("502045", "Cấu trúc dữ liệu và giải thuật 1", 4, "01", "2", "TS. Nguyễn Minh Đạo", 40, 40,
                    [(2, 1, "C402", "LT"), (5, 3, "C502-PM", "TH")]),
                sec("502045", "Cấu trúc dữ liệu và giải thuật 1", 4, "02", "1", "ThS. Trần Thanh Phước", 40, 22,
                    [(3, 2, "B304", "LT"), (5, 2, "A602-PM", "TH")]),
                sec("502045", "Cấu trúc dữ liệu và giải thuật 1", 4, "03", "1", "ThS. Lê Hoàng Nam", 40, 18,
                    [(4, 3, "E205", "LT"), (6, 3, "C503-PM", "TH")]),
            ],
        ),
        Course(
            code="503044",
            name="Cơ sở dữ liệu",
            credits=4,
            faculty="Công nghệ thông tin",
            has_lab=True,
            sections=[
                sec("503044", "Cơ sở dữ liệu", 4, "01", "1", "TS. Phạm Văn Huy", 40, 38,
                    [(2, 2, "C301", "LT"), (4, 3, "C504-PM", "TH")]),
                sec("503044", "Cơ sở dữ liệu", 4, "02", "1", "ThS. Võ Thị Hồng", 40, 40,
                    [(3, 3, "A405", "LT"), (5, 3, "C505-PM", "TH")]),
                sec("503044", "Cơ sở dữ liệu", 4, "03", "1", "ThS. Đặng Quốc Dũng", 40, 15,
                    [(4, 2, "B206", "LT"), (6, 2, "A603-PM", "TH")]),
                sec("503044", "Cơ sở dữ liệu", 4, "04", "1", "TS. Phạm Văn Huy", 40, 29,
                    [(2, 4, "C302", "LT"), (4, 4, "C501-PM", "TH")]),
            ],
        ),
        Course(
            code="503073",
            name="Lập trình Web và ứng dụng",
            credits=4,
            faculty="Công nghệ thông tin",
            has_lab=True,
            sections=[
                sec("503073", "Lập trình Web và ứng dụng", 4, "01", "1", "ThS. Mai Văn Mạnh", 35, 35,
                    [(2, 3, "C405", "LT"), (5, 2, "C506-PM", "TH")]),
                sec("503073", "Lập trình Web và ứng dụng", 4, "02", "1", "ThS. Mai Văn Mạnh", 35, 19,
                    [(3, 2, "C405", "LT"), (5, 4, "C506-PM", "TH")]),
                sec("503073", "Lập trình Web và ứng dụng", 4, "03", "1", "ThS. Huỳnh Tấn Đạt", 35, 24,
                    [(4, 4, "F302", "LT"), (6, 3, "A604-PM", "TH")]),
            ],
        ),
        Course(
            code="504008",
            name="Mạng máy tính",
            credits=3,
            faculty="Công nghệ thông tin",
            has_lab=False,
            sections=[
                sec("504008", "Mạng máy tính", 3, "01", None, "TS. Lê Văn Tuấn", 50, 41,
                    [(2, 2, "A501", "LT")]),
                sec("504008", "Mạng máy tính", 3, "02", None, "TS. Lê Văn Tuấn", 50, 26,
                    [(3, 3, "A502", "LT")]),
                sec("504008", "Mạng máy tính", 3, "03", None, "ThS. Bùi Quang Khải", 50, 12,
                    [(5, 1, "B401", "LT")]),
                sec("504008", "Mạng máy tính", 3, "04", None, "ThS. Bùi Quang Khải", 50, 30,
                    [(7, 2, "B402", "LT")]),
            ],
        ),
        Course(
            code="504045",
            name="Trí tuệ nhân tạo",
            credits=3,
            faculty="Công nghệ thông tin",
            has_lab=False,
            sections=[
                sec("504045", "Trí tuệ nhân tạo", 3, "01", None, "PGS.TS. Nguyễn Hữu Khánh", 45, 45,
                    [(3, 2, "E401", "LT")]),
                sec("504045", "Trí tuệ nhân tạo", 3, "02", None, "TS. Trần Gia Bảo", 45, 28,
                    [(4, 3, "E402", "LT")]),
                sec("504045", "Trí tuệ nhân tạo", 3, "03", None, "TS. Trần Gia Bảo", 45, 19,
                    [(6, 2, "E403", "LT")]),
            ],
        ),
        Course(
            code="502051",
            name="Hệ điều hành",
            credits=3,
            faculty="Công nghệ thông tin",
            has_lab=False,
            sections=[
                sec("502051", "Hệ điều hành", 3, "01", None, "ThS. Phan Thanh Hùng", 50, 33,
                    [(2, 3, "B301", "LT")]),
                sec("502051", "Hệ điều hành", 3, "02", None, "ThS. Phan Thanh Hùng", 50, 14,
                    [(4, 1, "B302", "LT")]),
                sec("502051", "Hệ điều hành", 3, "03", None, "TS. Ngô Đức Thịnh", 50, 21,
                    [(5, 3, "C204", "LT")]),
            ],
        ),
        Course(
            code="503042",
            name="Công nghệ phần mềm",
            credits=4,
            faculty="Công nghệ thông tin",
            has_lab=True,
            sections=[
                sec("503042", "Công nghệ phần mềm", 4, "01", "1", "TS. Trương Đình Tú", 40, 27,
                    [(2, 3, "C306", "LT"), (4, 2, "C507-PM", "TH")]),
                sec("503042", "Công nghệ phần mềm", 4, "02", "1", "ThS. Nguyễn Thị Lan", 40, 20,
                    [(3, 4, "C307", "LT"), (6, 4, "C507-PM", "TH")]),
                sec("503042", "Công nghệ phần mềm", 4, "03", "1", "TS. Trương Đình Tú", 40, 40,
                    [(5, 2, "B205", "LT"), (7, 3, "C502-PM", "TH")]),
            ],
        ),
        Course(
            code="504070",
            name="An toàn thông tin",
            credits=3,
            faculty="Công nghệ thông tin",
            has_lab=False,
            sections=[
                sec("504070", "An toàn thông tin", 3, "01", None, "TS. Đỗ Mạnh Cường", 45, 25,
                    [(3, 4, "F201", "LT")]),
                sec("504070", "An toàn thông tin", 3, "02", None, "TS. Đỗ Mạnh Cường", 45, 11,
                    [(6, 1, "F202", "LT")]),
            ],
        ),
        Course(
            code="306102",
            name="Triết học Mác – Lênin",
            credits=3,
            faculty="Khoa học xã hội & Nhân văn",
            has_lab=False,
            sections=[
                sec("306102", "Triết học Mác – Lênin", 3, "01", None, "ThS. Lý Minh Tâm", 80, 62,
                    [(2, 4, "A101", "LT")]),
                sec("306102", "Triết học Mác – Lênin", 3, "02", None, "ThS. Lý Minh Tâm", 80, 45,
                    [(4, 4, "A102", "LT")]),
                sec("306102", "Triết học Mác – Lênin", 3, "03", None, "TS. Hoàng Thị Mai", 80, 50,
                    [(6, 3, "M101", "LT")]),
            ],
        ),
        Course(
            code="001175",
            name="Tiếng Anh 4 (English 4)",
            credits=3,
            faculty="Ngoại ngữ",
            has_lab=False,
            sections=[
                sec("001175", "Tiếng Anh 4 (English 4)", 3, "01", None, "Ms. Sarah Nguyen", 30, 22,
                    [(2, 5, "F401", "LT"), (4, 5, "F401", "LT")]),
                sec("001175", "Tiếng Anh 4 (English 4)", 3, "02", None, "Mr. David Tran", 30, 17,
                    [(3, 5, "F402", "LT"), (5, 5, "F402", "LT")]),
                sec("001175", "Tiếng Anh 4 (English 4)", 3, "03", None, "Ms. Emily Le", 30, 29,
                    [(3, 1, "F403", "LT"), (6, 1, "F403", "LT")]),
            ],
        ),
        Course(
            code="501043",
            name="Xác suất thống kê ứng dụng",
            credits=3,
            faculty="Toán – Thống kê",
            has_lab=False,
            sections=[
                sec("501043", "Xác suất thống kê ứng dụng", 3, "01", None, "TS. Vũ Quốc Anh", 60, 44,
                    [(3, 1, "B201", "LT")]),
                sec("501043", "Xác suất thống kê ứng dụng", 3, "02", None, "TS. Vũ Quốc Anh", 60, 31,
                    [(5, 2, "B202", "LT")]),
                sec("501043", "Xác suất thống kê ứng dụng", 3, "03", None, "ThS. Đinh Thị Hạnh", 60, 20,
                    [(6, 4, "B203", "LT")]),
            ],
        ),
        Course(
            code="702011",
            name="Quản trị học",
            credits=3,
            faculty="Quản trị kinh doanh",
            has_lab=False,
            sections=[
                sec("702011", "Quản trị học", 3, "01", None, "ThS. Nguyễn Ngọc Trâm", 70, 39,
                    [(4, 2, "M201", "LT")]),
                sec("702011", "Quản trị học", 3, "02", None, "ThS. Nguyễn Ngọc Trâm", 70, 52,
                    [(5, 4, "M202", "LT")]),
            ],
        ),
        # --- Ngành Công nghệ sinh học (HK2/2026-2027) ---
        Course(
            code="602021",
            name="Hóa đại cương B",
            credits=2,
            faculty="Công nghệ sinh học",
            has_lab=False,
            sections=[
                sec("602021", "Hóa đại cương B", 2, "01", None, "TS. Trần Thị Minh Ngọc", 60, 42,
                    [(2, 2, "B201", "LT")]),
                sec("602021", "Hóa đại cương B", 2, "02", None, "TS. Trần Thị Minh Ngọc", 60, 28,
                    [(4, 2, "B202", "LT")]),
                sec("602021", "Hóa đại cương B", 2, "03", None, "ThS. Nguyễn Quốc Việt", 60, 60,
                    [(5, 3, "B203", "LT")]),
            ],
        ),
        Course(
            code="602024",
            name="Thí nghiệm hóa đại cương",
            credits=1,
            faculty="Công nghệ sinh học",
            has_lab=True,
            sections=[
                sec("602024", "Thí nghiệm hóa đại cương", 1, "01", "1", "ThS. Lê Thị Thanh Hà", 30, 21,
                    [(3, 2, "D301-TN", "TH")]),
                sec("602024", "Thí nghiệm hóa đại cương", 1, "01", "2", "ThS. Lê Thị Thanh Hà", 30, 18,
                    [(5, 2, "D301-TN", "TH")]),
                sec("602024", "Thí nghiệm hóa đại cương", 1, "02", "1", "ThS. Phạm Minh Trí", 30, 30,
                    [(4, 3, "D302-TN", "TH")]),
            ],
        ),
        Course(
            code="603062",
            name="Di truyền học",
            credits=2,
            faculty="Công nghệ sinh học",
            has_lab=False,
            sections=[
                sec("603062", "Di truyền học", 2, "01", None, "PGS.TS. Nguyễn Văn Hòa", 60, 35,
                    [(2, 3, "A301", "LT")]),
                sec("603062", "Di truyền học", 2, "02", None, "PGS.TS. Nguyễn Văn Hòa", 60, 24,
                    [(4, 1, "A302", "LT")]),
                sec("603062", "Di truyền học", 2, "03", None, "TS. Võ Thị Mỹ Hạnh", 60, 19,
                    [(6, 2, "A303", "LT")]),
            ],
        ),
        Course(
            code="603063",
            name="Thí nghiệm di truyền học",
            credits=1,
            faculty="Công nghệ sinh học",
            has_lab=True,
            sections=[
                sec("603063", "Thí nghiệm di truyền học", 1, "01", "1", "TS. Võ Thị Mỹ Hạnh", 30, 17,
                    [(3, 3, "D401-TN", "TH")]),
                sec("603063", "Thí nghiệm di truyền học", 1, "01", "2", "TS. Võ Thị Mỹ Hạnh", 30, 26,
                    [(6, 3, "D401-TN", "TH")]),
            ],
        ),
        Course(
            code="603146",
            name="Hóa sinh",
            credits=3,
            faculty="Công nghệ sinh học",
            has_lab=False,
            sections=[
                sec("603146", "Hóa sinh", 3, "01", None, "TS. Đặng Thị Kim Oanh", 60, 48,
                    [(3, 2, "C201", "LT")]),
                sec("603146", "Hóa sinh", 3, "02", None, "TS. Đặng Thị Kim Oanh", 60, 27,
                    [(5, 2, "C202", "LT")]),
                sec("603146", "Hóa sinh", 3, "03", None, "TS. Lý Hoàng Phúc", 60, 60,
                    [(2, 1, "C203", "LT")]),
            ],
        ),
        Course(
            code="C01145",
            name="Thống kê trong khoa học sự sống",
            credits=2,
            faculty="Công nghệ sinh học",
            has_lab=False,
            sections=[
                sec("C01145", "Thống kê trong khoa học sự sống", 2, "01", None, "TS. Bùi Minh Quân", 60, 30,
                    [(4, 3, "E301", "LT")]),
                sec("C01145", "Thống kê trong khoa học sự sống", 2, "02", None, "TS. Bùi Minh Quân", 60, 18,
                    [(6, 2, "E302", "LT")]),
            ],
        ),
        Course(
            code="D01121",
            name="GDTC 1 - Hatha Yoga",
            credits=0,
            faculty="Giáo dục thể chất",
            has_lab=False,
            sections=[
                sec("D01121", "GDTC 1 - Hatha Yoga", 0, "01", None, "ThS. Nguyễn Thị Tuyết", 40, 25,
                    [(2, 1, "NTĐ-T1", "TH")]),
                sec("D01121", "GDTC 1 - Hatha Yoga", 0, "02", None, "ThS. Nguyễn Thị Tuyết", 40, 22,
                    [(5, 3, "NTĐ-T1", "TH")]),
            ],
        ),
        Course(
            code="D01203",
            name="GDTC 2 - Võ cổ truyền",
            credits=0,
            faculty="Giáo dục thể chất",
            has_lab=False,
            sections=[
                sec("D01203", "GDTC 2 - Võ cổ truyền", 0, "01", None, "ThS. Trần Văn Hùng", 45, 31,
                    [(3, 4, "NTĐ-T2", "TH")]),
                sec("D01203", "GDTC 2 - Võ cổ truyền", 0, "02", None, "ThS. Trần Văn Hùng", 45, 20,
                    [(6, 1, "NTĐ-T2", "TH")]),
            ],
        ),
        Course(
            code="G01011",
            name="Cơ sở tin học 1",
            credits=2,
            faculty="Công nghệ thông tin",
            has_lab=True,
            sections=[
                sec("G01011", "Cơ sở tin học 1", 2, "01", "1", "ThS. Hồ Văn Dũng", 40, 29,
                    [(2, 4, "C504-PM", "TH")]),
                sec("G01011", "Cơ sở tin học 1", 2, "02", "1", "ThS. Hồ Văn Dũng", 40, 16,
                    [(5, 4, "C505-PM", "TH")]),
            ],
        ),
        Course(
            code="L00049",
            name="Kỹ năng thiết yếu — Chuyển hóa cảm xúc",
            credits=0,
            faculty="Kỹ năng mềm",
            has_lab=False,
            sections=[
                sec("L00049", "Kỹ năng thiết yếu — Chuyển hóa cảm xúc", 0, "01", None, "ThS. Phạm Ngọc Anh", 80, 40,
                    [(6, 4, "M301", "LT")]),
                sec("L00049", "Kỹ năng thiết yếu — Chuyển hóa cảm xúc", 0, "02", None, "ThS. Phạm Ngọc Anh", 80, 51,
                    [(7, 2, "M302", "LT")]),
            ],
        ),
        Course(
            code="L00052",
            name="Kỹ năng thiết yếu — Kỹ năng tự học",
            credits=0,
            faculty="Kỹ năng mềm",
            has_lab=False,
            sections=[
                sec("L00052", "Kỹ năng thiết yếu — Kỹ năng tự học", 0, "01", None, "ThS. Đỗ Thị Thu Thảo", 80, 36,
                    [(4, 4, "M303", "LT")]),
                sec("L00052", "Kỹ năng thiết yếu — Kỹ năng tự học", 0, "02", None, "ThS. Đỗ Thị Thu Thảo", 80, 44,
                    [(7, 3, "M304", "LT")]),
            ],
        ),
    ]


class TDTUSandboxAdapter(PortalAdapter):
    """Thread-safe local simulator of the TDTU course registration portal."""

    mode = "sandbox"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._profile: Optional[StudentProfile] = None
        self._courses: List[Course] = _build_initial_catalog()
        self._registered_ids: List[str] = []
        self._captcha_enabled: bool = False
        self._captcha_store = SandboxChallengeStore()

    def is_captcha_enabled(self) -> bool:
        with self._lock:
            return self._captcha_enabled

    def set_captcha_enabled(self, enabled: bool) -> bool:
        with self._lock:
            self._captcha_enabled = bool(enabled)
            if not self._captcha_enabled:
                self._captcha_store.clear()
            return self._captcha_enabled

    def _find_section(self, section_id: str) -> Optional[Section]:
        for course in self._courses:
            for sec in course.sections:
                if sec.section_id == section_id:
                    return sec
        return None

    def login(self, mssv: str, password: str = "", cookie: str = "") -> StudentProfile:
        cleaned = (mssv or "").strip().upper()
        if not cleaned:
            cleaned = "52200123"
        with self._lock:
            self._profile = StudentProfile(
                mssv=cleaned,
                full_name=f"Sinh viên TDTU ({cleaned})",
                faculty="Công nghệ thông tin — Cơ sở Tân Phong",
                semester="HK2 / 2026–2027 (Mô phỏng TDTU)",
                mode=self.mode,
            )
            return copy.deepcopy(self._profile)

    def logout(self) -> None:
        with self._lock:
            self._profile = None

    def get_profile(self) -> Optional[StudentProfile]:
        with self._lock:
            return copy.deepcopy(self._profile) if self._profile else None

    def list_courses(self, query: str = "") -> List[Course]:
        q = (query or "").strip().lower()
        with self._lock:
            if not q:
                return copy.deepcopy(self._courses)
            return [
                copy.deepcopy(c)
                for c in self._courses
                if q in c.code.lower() or q in c.name.lower() or q in c.faculty.lower()
            ]

    def get_registered(self) -> List[Section]:
        with self._lock:
            result = []
            for sid in self._registered_ids:
                sec = self._find_section(sid)
                if sec:
                    result.append(copy.deepcopy(sec))
            return result

    def register_section(self, section_id: str, verification: Optional[Dict] = None) -> RegistrationResult:
        with self._lock:
            if not self._profile:
                return RegistrationResult(False, "AUTH_REQUIRED", "Vui lòng đăng nhập tài khoản TDTU trước.")

            target = self._find_section(section_id)
            if not target:
                return RegistrationResult(False, "ERROR", f"Không tìm thấy lớp học phần {section_id}.")

            # Check if course already registered
            for sid in self._registered_ids:
                existing = self._find_section(sid)
                if existing and existing.course_code == target.course_code:
                    return RegistrationResult(
                        False,
                        "ALREADY_REGISTERED",
                        f"Môn {target.course_code} đã được đăng ký ({existing.section_id}).",
                        copy.deepcopy(existing),
                    )

            # Check schedule conflict against registered sections
            occupied = set()
            for sid in self._registered_ids:
                existing = self._find_section(sid)
                if existing:
                    occupied.update(existing.slot_keys())
            for key in target.slot_keys():
                if key in occupied:
                    return RegistrationResult(
                        False,
                        "CONFLICT",
                        f"Lớp {target.section_id} bị trùng lịch (Thứ {key[0]}, Ca {key[1]}) với môn đã đăng ký.",
                    )

            if target.is_full:
                return RegistrationResult(
                    False,
                    "FULL",
                    f"Lớp {target.section_id} đã hết chỗ ({target.enrolled}/{target.capacity}).",
                    copy.deepcopy(target),
                )

            if self._captcha_enabled:
                ver = verification or {}
                user_ans = str(ver.get("captcha_text", "")).strip()
                if not user_ans:
                    challenge = self._captcha_store.create(target.section_id)
                    return RegistrationResult(
                        False,
                        "VERIFICATION_REQUIRED",
                        f"[Sandbox CAPTCHA Lab] Vui lòng nhập mã xác nhận trong hình cho lớp {target.section_id}.",
                        copy.deepcopy(target),
                        challenge=challenge,
                    )
                if not self._captcha_store.verify(target.section_id, user_ans):
                    return RegistrationResult(
                        False,
                        "ERROR",
                        f"[Sandbox CAPTCHA Lab] Mã CAPTCHA không đúng hoặc đã hết hạn cho lớp {target.section_id}.",
                        copy.deepcopy(target),
                    )

            target.enrolled += 1
            self._registered_ids.append(target.section_id)
            return RegistrationResult(
                True,
                "OK",
                f"Đăng ký thành công {target.course_code} — Nhóm {target.group_id}"
                + (f" Tổ {target.lab_id}" if target.lab_id else "")
                + f" ({target.enrolled}/{target.capacity}).",
                copy.deepcopy(target),
            )

    def drop_section(self, section_id: str) -> RegistrationResult:
        with self._lock:
            if not self._profile:
                return RegistrationResult(False, "AUTH_REQUIRED", "Vui lòng đăng nhập trước.")
            if section_id not in self._registered_ids:
                return RegistrationResult(False, "ERROR", f"Bạn chưa đăng ký lớp {section_id}.")
            target = self._find_section(section_id)
            self._registered_ids.remove(section_id)
            if target and target.enrolled > 0:
                target.enrolled -= 1
            return RegistrationResult(
                True,
                "OK",
                f"Đã hủy đăng ký lớp {section_id}.",
                copy.deepcopy(target) if target else None,
            )

    def simulate_seat_drop(self, section_id: Optional[str] = None) -> List[Dict]:
        """Free 1 seat in the specified full section (or all full sections) to test Auto-Sniper."""
        freed: List[Dict] = []
        with self._lock:
            for course in self._courses:
                for sec in course.sections:
                    if section_id and sec.section_id != section_id:
                        continue
                    if sec.is_full and sec.enrolled > 0:
                        sec.enrolled -= 1
                        freed.append(
                            {
                                "section_id": sec.section_id,
                                "course_name": sec.course_name,
                                "remaining": sec.remaining,
                            }
                        )
        return freed

    def reset_sandbox(self) -> None:
        """Restore initial catalog and clear registered courses."""
        with self._lock:
            self._courses = _build_initial_catalog()
            self._registered_ids = []
