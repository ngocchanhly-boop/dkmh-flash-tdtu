"""TDTU Live Adapter — connects directly from the student's local machine to TDTU portal.

Supports TDTU's real ASP.NET WebForms portal (https://dkmh.tdtu.edu.vn/default.aspx):
  1. Direct SSO URL login (recommended): paste the redirect link from stdportal.tdtu.edu.vn
     (e.g. https://dkmh.tdtu.edu.vn/default.aspx?go=home&Token=...&RequestId=...)
  2. Session Cookie login (ASP.NET_SessionId)
  3. Direct MSSV + password POST (when login endpoint allows direct form auth)

Zero external dependencies (Python stdlib urllib + CookieJar + html.parser).
Never writes credentials or tokens to disk.
"""

from __future__ import annotations

import base64
import gzip
import http.cookiejar
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple

from backend.adapters.base import PortalAdapter, RegistrationResult
from backend.models import Course, Section, StudentProfile, TimeSlot


DEFAULT_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "config",
    "tdtu_live.json",
)


class _TDTUHtmlInspector(HTMLParser):
    """Lightweight HTML parser for TDTU ASP.NET WebForms (dkmh.tdtu.edu.vn/default.aspx)."""

    def __init__(self) -> None:
        super().__init__()
        self.links: List[Tuple[str, str]] = []  # (href, text)
        self.hidden_inputs: Dict[str, str] = {}
        self.text_chunks: List[str] = []
        self._in_a = False
        self._current_href = ""
        self._current_a_text: List[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        t = tag.lower()
        if t in ("script", "style"):
            self._skip_depth += 1
            return
        if t == "a":
            self._in_a = True
            self._current_href = attr_map.get("href", "")
            self._current_a_text = []
        elif t == "input":
            if attr_map.get("type", "").lower() == "hidden" and attr_map.get("name"):
                self.hidden_inputs[attr_map["name"]] = attr_map.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style") and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if t == "a" and self._in_a:
            label = " ".join("".join(self._current_a_text).split())
            if self._current_href or label:
                self.links.append((self._current_href, label))
            self._in_a = False
            self._current_href = ""
            self._current_a_text = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        cleaned = data.strip()
        if cleaned:
            self.text_chunks.append(cleaned)
            if self._in_a:
                self._current_a_text.append(cleaned)


def parse_tdtu_portal_html(html: str) -> Dict:
    """Extract student info, semester, menu links, and ASP.NET WebForms state from dkmh.tdtu.edu.vn."""
    parser = _TDTUHtmlInspector()
    parser.feed(html or "")

    full_text = "\n".join(parser.text_chunks)

    # Extract semester badge like HK2/2026-2027
    sem_match = re.search(r"HK\s*\d+\s*/\s*\d{4}\s*-\s*\d{4}", full_text, re.IGNORECASE)
    semester = sem_match.group(0).replace(" ", "") if sem_match else "Đợt ĐKMH hiện tại (TDTU Live)"

    # Extract student name from "Chào <Name>" or sidebar
    name_match = re.search(r"Chào\s+([^\n|<]+)", full_text)
    full_name = name_match.group(1).strip() if name_match else ""

    # Extract MSSV like (52200123) or (626H0057)
    mssv_match = re.search(r"\(([A-Z0-9]{6,12})\)", full_text)
    mssv = mssv_match.group(1).strip() if mssv_match else ""

    # Extract Major / Ngành
    major_match = re.search(r"Ngành\s*\|\s*Major:\s*([^\n]+)", full_text)
    faculty = major_match.group(1).strip() if major_match else "Đại học Tôn Đức Thắng (Live Mode)"

    # Classify discovered menu links
    discovered_menus: Dict[str, str] = {}
    registration_open = False
    for href, label in parser.links:
        low_label = label.lower()
        low_href = href.lower()
        if (
            "đăng ký môn học" in low_label
            or "course registration" in low_label
            or "go=dky" in low_href
            or "go=dkmh" in low_href
        ):
            if "default.aspx" in low_href or "go=" in low_href:
                discovered_menus["register"] = href
                registration_open = True
        elif "môn học đã đăng ký" in low_label or "enrolled courses" in low_label:
            discovered_menus["enrolled"] = href
        elif "xem tkb" in low_label or "study schedule" in low_label:
            discovered_menus["timetable"] = href
        elif "kq đăng ký khht" in low_label or "study plan" in low_label:
            discovered_menus["study_plan"] = href

    # Check if login succeeded on ASP.NET portal
    logged_in_banner = (
        "đăng nhập thành công" in full_text.lower()
        or "logged in successfully" in full_text.lower()
        or bool(full_name)
        or bool(mssv)
    )

    return {
        "mssv": mssv,
        "full_name": full_name,
        "faculty": faculty,
        "semester": semester,
        "logged_in_banner": logged_in_banner,
        "registration_open": registration_open,
        "menus": discovered_menus,
        "aspnet_state": {
            k: v
            for k, v in parser.hidden_inputs.items()
            if k in ("__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION")
        },
    }


class _TDTUTableParser(HTMLParser):
    """Extract rows and cells from ASP.NET GridView HTML tables on dkmh.tdtu.edu.vn."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: List[List[str]] = []
        self._in_tr = False
        self._in_cell = False
        self._current_row: List[str] = []
        self._current_cell: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._in_tr = True
            self._current_row = []
        elif t in ("td", "th") and self._in_tr:
            self._in_cell = True
            self._current_cell = []
        elif t == "img" and self._in_cell:
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            src = (attr_map.get("src", "") + " " + attr_map.get("alt", "")).lower()
            if any(tok in src for tok in ("ok", "check", "allow", "true", "yes", "tick")):
                self._current_cell.append("ALLOWED")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            text = " ".join("".join(self._current_cell).split())
            self._current_row.append(text)
            self._in_cell = False
            self._current_cell = []
        elif t == "tr" and self._in_tr:
            if self._current_row:
                self.rows.append(self._current_row)
            self._in_tr = False
            self._current_row = []

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            cleaned = data.strip()
            if cleaned:
                self._current_cell.append(cleaned)


def parse_tdtu_study_plan_html(html: str) -> List[Dict]:
    """Parse 'Kết quả đăng ký kế hoạch học tập' table from dkmh.tdtu.edu.vn.

    Columns: STT | Mã MH | Tên môn học | TC | Cho phép | Lý do | Ngày đăng ký
    """
    tp = _TDTUTableParser()
    tp.feed(html or "")
    items: List[Dict] = []
    code_re = re.compile(r"^[A-Z0-9]{5,8}$")

    for row in tp.rows:
        if len(row) < 4:
            continue
        if not row[0].isdigit():
            continue
        code = row[1].strip().upper()
        if not code_re.match(code):
            continue
        name = row[2].strip()
        try:
            credits = int(row[3].strip())
        except ValueError:
            credits = 0
        perm_raw = row[4].strip() if len(row) > 4 else ""
        allowed = ("ALLOWED" in perm_raw) or ("✓" in perm_raw) or (perm_raw == "")
        reason = row[5].strip() if len(row) > 5 else ""
        reg_date = row[6].strip() if len(row) > 6 else ""
        items.append(
            {
                "code": code,
                "name": name,
                "credits": credits,
                "allowed": allowed,
                "reason": reason,
                "registered_at": reg_date,
            }
        )
    return items


def parse_tdtu_enrolled_html(html: str) -> List[Section]:
    """Parse 'Môn học đã đăng ký | Enrolled courses' HTML table from dkmh.tdtu.edu.vn."""
    tp = _TDTUTableParser()
    tp.feed(html or "")
    sections: List[Section] = []
    code_re = re.compile(r"^[A-Z0-9]{5,8}$")

    for row in tp.rows:
        if len(row) < 4:
            continue
        # Handle tables with or without leading STT column
        offset = 1 if row[0].isdigit() else 0
        if len(row) <= offset + 2:
            continue
        code = row[offset].strip().upper()
        if not code_re.match(code):
            continue
        name = row[offset + 1].strip()
        group_id = "01"
        lab_id = None
        credits = 3
        for cell in row[offset + 2 :]:
            c = cell.strip()
            if re.match(r"^\d{2}$", c) and group_id == "01":
                group_id = c
            elif len(c) == 1 and c.isdigit() and 0 <= int(c) <= 6:
                credits = int(c)
        sid = f"{code}-N{group_id}" + (f"-T{lab_id}" if lab_id else "")
        sections.append(
            Section(
                section_id=sid,
                course_code=code,
                course_name=name,
                credits=credits,
                group_id=group_id,
                lab_id=lab_id,
                lecturer="TDTU",
                capacity=40,
                enrolled=1,
                slots=[],
            )
        )
    return sections


def parse_tdtu_period_mask(mask: str) -> List[int]:
    """Decode TDTU's 15-16 char period mask into TDTU shift numbers (Ca 1..Ca 5).

    Examples from real dkmh.tdtu.edu.vn/default.aspx?go=dky:
      '123-------------' -> [1] (Ca 1: Tiết 1-3, indices 0-2)
      '---456----------' -> [2] (Ca 2: Tiết 4-6, indices 3-5)
      '------789-------' -> [3] (Ca 3: Tiết 7-9, indices 6-8)
      '---------012----' -> [4] (Ca 4: Tiết 10-12, indices 9-11)
      '------------345-' -> [5] (Ca 5: Tiết 13-15, indices 12-15)
    """
    cleaned = mask.strip()
    shifts: List[int] = []
    ranges = [(1, 0, 3), (2, 3, 6), (3, 6, 9), (4, 9, 12), (5, 12, 16)]
    for shift_num, start, end in ranges:
        seg = cleaned[start:end]
        if any(ch.isdigit() for ch in seg):
            shifts.append(shift_num)
    return shifts


def parse_tdtu_schedule_cell(cell_text: str) -> List[TimeSlot]:
    """Parse TDTU's 'Lịch học: Tiết - Thứ - Phòng - Tuần' cell into TimeSlot objects."""
    slots: List[TimeSlot] = []
    seen: set[Tuple[int, int]] = set()
    # Match patterns like: "---------012----, Thứ 4, Phòng C402," or "123-------------, Thứ 2, Phòng ,"
    pattern = re.compile(
        r"([0-9-]{10,17})\s*,\s*(Thứ\s*([2-7])|CN)\s*,\s*Phòng\s*([^,\n]*)",
        re.IGNORECASE,
    )
    for m in pattern.finditer(cell_text or ""):
        mask = m.group(1)
        day_digit = m.group(3)
        day = int(day_digit) if day_digit else 7  # Map CN to 7 as fallback
        room = (m.group(4) or "").strip() or "TDTU"
        for shift in parse_tdtu_period_mask(mask):
            if (day, shift) not in seen:
                seen.add((day, shift))
                slots.append(TimeSlot(day=day, shift=shift, room=room, kind="LT"))
    return slots


# Broad CAPTCHA / human-verification detector patterns (manual verification only — no bypass)
CAPTCHA_PATTERNS: List[Tuple[str, str]] = [
    (r"recaptcha|g-recaptcha", "Google reCAPTCHA"),
    (r"turnstile|cf-turnstile", "Cloudflare Turnstile"),
    (r"hcaptcha|h-captcha", "hCaptcha"),
    (r"cf-challenge|verify you are human|human verification|security challenge", "Thử thách xác minh bảo mật"),
    (r"captcha|mã bảo mật|mã xác nhận", "Mã CAPTCHA hình ảnh"),
]


def detect_captcha_challenge(url: str, html: str) -> Dict:
    """Detect any CAPTCHA or human-verification challenge in URL or HTML (for manual pause/resume)."""
    sample = f"{url or ''} {(html or '')[:100000]}".lower()
    matched_types: List[str] = []
    for pattern, label in CAPTCHA_PATTERNS:
        if re.search(pattern, sample, re.IGNORECASE):
            matched_types.append(label)
    return {
        "detected": bool(matched_types),
        "types": matched_types,
        "summary": ", ".join(matched_types) if matched_types else "",
    }


class _TDTUDkyPageParser(HTMLParser):
    """Parse real TDTU ASP.NET WebForms registration page (default.aspx?go=dky)."""

    def __init__(self) -> None:
        super().__init__()
        self.hidden_inputs: Dict[str, str] = {}
        self.submit_buttons: List[Tuple[str, str]] = []  # (name, value)
        self.postback_links: List[Tuple[str, str]] = []  # (event_target, id_or_href)
        self.form_action: str = ""
        self.page_checkboxes: List[Dict] = []  # checkboxes outside table rows (e.g., "Tôi đã đọc và hiểu...")
        self.rows: List[Dict] = []  # {cells: [str], checkboxes: [{name, value, checked}]}
        self.captcha_field: Optional[str] = None
        self.captcha_img_src: Optional[str] = None
        self.password_confirm_field: Optional[str] = None
        self._in_tr = False
        self._in_cell = False
        self._current_cells: List[str] = []
        self._current_checkboxes: List[Dict] = []
        self._current_cell_text: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "form" and not self.form_action:
            self.form_action = attr_map.get("action", "")
        elif t == "a":
            href = attr_map.get("href", "")
            if "__doPostBack" in href:
                m = re.search(r"__doPostBack\(\s*['\"]([^'\"]+)['\"]", href)
                if m:
                    self.postback_links.append((m.group(1), attr_map.get("id", "")))
        elif t == "tr":
            self._in_tr = True
            self._current_cells = []
            self._current_checkboxes = []
        elif t in ("td", "th") and self._in_tr:
            self._in_cell = True
            self._current_cell_text = []
        elif t == "img":
            src = attr_map.get("src", "")
            alt = attr_map.get("alt", "")
            img_id = attr_map.get("id", "")
            combined = f"{src} {alt} {img_id}".lower()
            if any(tok in combined for tok in ("captcha", "verify", "mabaomat", "securitycode", "imagecode")):
                self.captcha_img_src = src
        elif t == "input":
            itype = attr_map.get("type", "").lower()
            name = attr_map.get("name", "")
            val = attr_map.get("value", "")
            low_id_name = f"{name} {attr_map.get('id', '')} {attr_map.get('placeholder', '')}".lower()
            if itype == "hidden" and name:
                self.hidden_inputs[name] = val
            elif itype in ("submit", "button") and name:
                self.submit_buttons.append((name, val))
            elif itype == "password" and name:
                self.password_confirm_field = name
            elif itype in ("text", "") and name and any(
                tok in low_id_name for tok in ("captcha", "mabaomat", "maxacnhan", "verify", "securitycode")
            ):
                self.captcha_field = name
            elif itype == "checkbox" and name:
                checked = "checked" in attr_map
                disabled = "disabled" in attr_map
                cb = {"name": name, "value": val or "on", "checked": checked, "disabled": disabled}
                if self._in_tr:
                    self._current_checkboxes.append(cb)
                else:
                    self.page_checkboxes.append(cb)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            text = " ".join("".join(self._current_cell_text).split())
            self._current_cells.append(text)
            self._in_cell = False
            self._current_cell_text = []
        elif t == "tr" and self._in_tr:
            if self._current_cells:
                self.rows.append({"cells": self._current_cells, "checkboxes": self._current_checkboxes})
            self._in_tr = False

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            cleaned = data.strip()
            if cleaned:
                self._current_cell_text.append(cleaned + " ")


def parse_tdtu_dky_page_html(html: str) -> Dict:
    """Parse real TDTU default.aspx?go=dky HTML into Courses, Sections, and ASP.NET form metadata."""
    p = _TDTUDkyPageParser()
    p.feed(html or "")

    code_re = re.compile(r"^[A-Z0-9]{5,8}$")
    cap_re = re.compile(r"(\d+)\s*/\s*(\d+)")

    courses_map: Dict[str, Course] = {}
    checkbox_map: Dict[str, Dict] = {}  # section_id -> {name, value, checked, disabled}
    checked_section_ids: List[str] = []

    for row in p.rows:
        cells = row["cells"]
        cbs = row["checkboxes"]
        if len(cells) < 5:
            continue

        # Locate course code cell (col 1 or col 2 when 2 checkbox cols exist)
        code_idx = -1
        for i in range(min(4, len(cells))):
            if code_re.match(cells[i].strip().upper()):
                code_idx = i
                break
        if code_idx == -1 or code_idx + 3 >= len(cells):
            continue

        code = cells[code_idx].strip().upper()
        name = cells[code_idx + 1].strip()

        # Find SL/Tối đa (e.g., "128/125" or "30/35") first — works for BOTH 8-col (no Số TC) and 9-col (with Số TC) tables
        enrolled, capacity = 0, 40
        cap_idx = -1
        for j in range(code_idx + 2, min(len(cells), code_idx + 7)):
            cm = cap_re.search(cells[j])
            if cm:
                enrolled, capacity = int(cm.group(1)), int(cm.group(2))
                cap_idx = j
                break

        if cap_idx == code_idx + 3:
            # Real TDTU 8-column layout: [cb1, cb2, Mã MH, Môn học, Nhóm, SL/Tối đa, SL ĐK đầy, Lịch học]
            credits = 0
            group_id = cells[code_idx + 2].strip() or "01"
        elif cap_idx >= code_idx + 4:
            # 9-column layout with Số TC: [cb1, cb2, Mã MH, Môn học, Số TC, Nhóm, SL/Tối đa, ...]
            credits_raw = cells[code_idx + 2].strip()
            credits = int(credits_raw) if credits_raw.isdigit() else 0
            group_id = cells[code_idx + 3].strip() or "01"
        else:
            # Fallback if no SL/Tối đa pattern found
            cap_idx = code_idx + 3
            credits = 0
            group_id = cells[code_idx + 2].strip() or "01"

        # Waitlist count ("SL ĐK nhóm đầy") is typically the integer cell right after SL/Tối đa
        waitlist_count = 0
        if cap_idx + 1 < len(cells) and cells[cap_idx + 1].strip().isdigit():
            waitlist_count = int(cells[cap_idx + 1].strip())

        # Schedule cell is the first cell after cap_idx containing "Thứ", "Phòng", or period mask "---"
        sched_text = ""
        lecturer = "TDTU"
        for j in range(cap_idx + 1, len(cells)):
            cell_low = cells[j].lower()
            if "thứ" in cell_low or "---" in cells[j] or "phòng" in cell_low:
                sched_text = cells[j].strip()
                if j + 1 < len(cells) and cells[j + 1].strip():
                    lecturer = cells[j + 1].strip()
                break

        slots = parse_tdtu_schedule_cell(sched_text)
        section_id = f"{code}-N{group_id}"
        if section_id in checkbox_map:
            section_id = f"{code}-N{group_id}-{len(checkbox_map) + 1}"

        # Split dotted lab group like "01.1" into group_id="01", lab_id="1"
        base_group, lab_id = (group_id.split(".", 1) if "." in group_id else (group_id, None))

        primary_cb = cbs[0] if cbs else None
        waitlist_cb = cbs[1] if len(cbs) > 1 else None
        is_checked = bool(primary_cb and primary_cb["checked"])
        is_disabled = bool(primary_cb and primary_cb.get("disabled"))
        can_waitlist = bool(waitlist_cb and not waitlist_cb.get("disabled"))
        waitlist_checked = bool(waitlist_cb and waitlist_cb["checked"])

        sec = Section(
            section_id=section_id,
            course_code=code,
            course_name=name,
            credits=credits,
            group_id=base_group,
            lab_id=lab_id,
            lecturer=lecturer,
            capacity=capacity,
            enrolled=enrolled,
            slots=slots,
            raw_schedule=sched_text,
            waitlist_count=waitlist_count,
            is_checked=is_checked,
            is_disabled=is_disabled,
            can_waitlist=can_waitlist,
            waitlist_checked=waitlist_checked,
        )

        if code not in courses_map:
            courses_map[code] = Course(
                code=code,
                name=name,
                credits=credits,
                faculty="TDTU",
                has_lab=("thí nghiệm" in name.lower() or "thực hành" in name.lower() or lab_id is not None),
                sections=[],
            )
        courses_map[code].sections.append(sec)

        if primary_cb:
            checkbox_map[section_id] = primary_cb
            if is_checked:
                checked_section_ids.append(section_id)

    register_btn = None
    drop_btn = None
    confirm_btn = None
    for bname, bval in p.submit_buttons:
        low_v = bval.lower()
        low_n = bname.lower()
        if "hủy" in low_v and "đầy" not in low_v:
            drop_btn = (bname, bval)
        elif "đăng ký" in low_v and "hủy" not in low_v:
            register_btn = (bname, bval)
        elif any(tok in low_v for tok in ("xác nhận", "đồng ý", "lưu", "chấp nhận", "tiếp tục")) or any(
            tok in low_n for tok in ("confirm", "xacnhan", "dongy", "btnok", "btnsave")
        ):
            confirm_btn = (bname, bval)

    register_postback = None
    drop_postback = None
    for target, link_id in p.postback_links:
        comb = f"{target} {link_id}".lower()
        if "cmddangky" in comb or ("dangky" in comb and "huy" not in comb and "hangdoi" not in comb):
            register_postback = target
        elif "cmdhuymondk" in comb and "hangdoi" not in comb:
            drop_postback = target

    captcha_scan = detect_captcha_challenge("", html)
    return {
        "courses": list(courses_map.values()),
        "checkbox_map": checkbox_map,
        "page_checkboxes": p.page_checkboxes,
        "checked_section_ids": checked_section_ids,
        "hidden_inputs": p.hidden_inputs,
        "form_action": p.form_action,
        "register_btn": register_btn,
        "register_postback": register_postback,
        "drop_btn": drop_btn,
        "drop_postback": drop_postback,
        "confirm_btn": confirm_btn,
        "captcha_field": p.captcha_field,
        "captcha_img_src": p.captcha_img_src,
        "captcha_detected": bool(p.captcha_field or captcha_scan["detected"]),
        "captcha_summary": captcha_scan["summary"] or ("Mã CAPTCHA hình ảnh" if p.captcha_field else ""),
        "password_confirm_field": p.password_confirm_field,
    }


def extract_tdtu_alert_message(html: str) -> str:
    """Extract Vietnamese alert/notification text from TDTU WebForms response HTML (JS alert or message span)."""
    text = html or ""
    # 1. JS alert('...') or alert("...")
    m = re.search(r"alert\(\s*['\"]([^'\"]{4,300})['\"]\s*\)", text, re.IGNORECASE)
    if m:
        return m.group(1).replace("\\n", " ").strip()
    # 2. Common ASP.NET message spans (lblThongBao, lblMsg, lblError, div alert)
    m2 = re.search(
        r"<(?:span|div|p)[^>]*id=['\"][^'\"]*(?:thongbao|msg|error|warning|ketqua)[^'\"]*['\"][^>]*>(.*?)</(?:span|div|p)>",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if m2:
        cleaned = re.sub(r"<[^>]+>", " ", m2.group(1))
        cleaned = " ".join(cleaned.split()).strip()
        if cleaned:
            return cleaned[:260]
    return ""


def parse_stdportal_login_token(html: str) -> str:
    """Extract ASP.NET Core __RequestVerificationToken from stdportal.tdtu.edu.vn login page."""
    parser = _TDTUHtmlInspector()
    parser.feed(html or "")
    return parser.hidden_inputs.get("__RequestVerificationToken", "")


def find_dkmh_sso_link(html: str, base_url: str = "https://stdportal.tdtu.edu.vn") -> Optional[str]:
    """Find the 'Đăng ký môn học' SSO redirect URL inside the authenticated stdportal dashboard HTML."""
    parser = _TDTUHtmlInspector()
    parser.feed(html or "")

    # Pass 1: Look for direct link to dkmh.tdtu.edu.vn in <a> tags
    for href, label in parser.links:
        if "dkmh.tdtu.edu.vn" in href.lower():
            return urllib.parse.urljoin(base_url, href)

    # Pass 2: Look for menu link labeled "Đăng ký môn học" or "Course registration"
    for href, label in parser.links:
        low = label.lower()
        if ("đăng ký môn học" in low or "course registration" in low or "dkmh" in href.lower()) and href and not href.startswith("#"):
            return urllib.parse.urljoin(base_url, href)

    # Pass 3: Fallback regex scan for dkmh.tdtu.edu.vn URL inside inline scripts/onclick attributes
    m = re.search(r"https?://dkmh\.tdtu\.edu\.vn[^\s\"'<>]+", html or "", re.IGNORECASE)
    if m:
        return m.group(0).replace("&amp;", "&")
    return None


class TDTULiveAdapter(PortalAdapter):
    """Direct HTTP session adapter for Ton Duc Thang University (dkmh.tdtu.edu.vn)."""

    mode = "live"

    def __init__(self, config_path: str = DEFAULT_CONFIG_PATH) -> None:
        self._lock = threading.RLock()
        self._config_path = config_path
        self._config: Dict = self._load_config()
        self._cookie_jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._cookie_jar))
        self._raw_cookie: str = ""
        self._session_password: str = ""
        self._profile: Optional[StudentProfile] = None
        self._portal_meta: Dict = {}
        self._stdportal_home_url: str = ""
        self._stdportal_html: str = ""
        self._dky_cache: Optional[Dict] = None
        self._dky_cache_ts: float = 0.0

    def _load_config(self) -> Dict:
        if os.path.exists(self._config_path):
            with open(self._config_path, "r", encoding="utf-8") as f:
                return json.load(f)
        return {
            "school": "Đại học Tôn Đức Thắng (TDTU)",
            "portal_type": "aspnet_webforms",
            "base_url": "https://stdportal.tdtu.edu.vn",
            "dkmh_base_url": "https://dkmh.tdtu.edu.vn",
            "login_path": "/Login/SignIn",
            "home_path": "/default.aspx?go=home",
            "courses_path": "/default.aspx?go=dkmh",
            "registered_path": "/default.aspx?go=kqdk",
            "register_path": "/default.aspx?go=dkmh",
            "drop_path": "/default.aspx?go=dkmh",
            "mssv_field": "user",
            "password_field": "pass",
            "timeout_seconds": 12,
            "min_retry_interval_seconds": 2.0,
        }

    def get_config(self) -> Dict:
        with self._lock:
            return dict(self._config)

    def get_portal_meta(self) -> Dict:
        with self._lock:
            return dict(self._portal_meta)

    def update_config(self, updates: Dict) -> Dict:
        allowed_keys = {
            "base_url",
            "dkmh_base_url",
            "login_path",
            "home_path",
            "courses_path",
            "registered_path",
            "register_path",
            "drop_path",
            "mssv_field",
            "password_field",
            "timeout_seconds",
            "min_retry_interval_seconds",
        }
        with self._lock:
            for k, v in updates.items():
                if k in allowed_keys:
                    if k == "min_retry_interval_seconds":
                        v = max(2.0, float(v))
                    elif k == "timeout_seconds":
                        v = max(3, min(30, int(v)))
                    self._config[k] = v
            os.makedirs(os.path.dirname(self._config_path), exist_ok=True)
            with open(self._config_path, "w", encoding="utf-8") as f:
                json.dump(self._config, f, ensure_ascii=False, indent=2)
            return dict(self._config)

    def _fetch_text(
        self,
        url: str,
        method: str = "GET",
        form_data: Optional[Dict] = None,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, str]:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip",
        }
        if self._raw_cookie:
            headers["Cookie"] = self._raw_cookie
        if extra_headers:
            headers.update(extra_headers)

        data = None
        if form_data is not None:
            data = urllib.parse.urlencode(form_data).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        timeout = int(self._config.get("timeout_seconds", 12))
        with self._opener.open(req, timeout=timeout) as resp:
            raw_bytes = resp.read()
            if (resp.headers.get("Content-Encoding") or "").lower() == "gzip" or raw_bytes[:2] == b"\x1f\x8b":
                try:
                    raw_bytes = gzip.decompress(raw_bytes)
                except Exception:
                    pass
            raw = raw_bytes.decode("utf-8", errors="replace")
            return resp.status, raw

    def _request_json(self, base: str, path: str, method: str = "GET", payload: Optional[Dict] = None) -> Dict:
        url = base.rstrip("/") + "/" + path.lstrip("/")
        headers = {
            "User-Agent": "Mozilla/5.0 (TDTU-AutoReg-Local/1.0)",
            "Accept": "application/json, text/plain, */*",
        }
        if self._raw_cookie:
            headers["Cookie"] = self._raw_cookie

        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        timeout = int(self._config.get("timeout_seconds", 12))
        with self._opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return {"raw_html": raw[:800], "status": resp.status}

    def login(self, mssv: str, password: str = "", cookie: str = "", sso_url: str = "") -> StudentProfile:
        cleaned_mssv = (mssv or "").strip().upper()
        cleaned_cookie = (cookie or "").strip()
        cleaned_sso = (sso_url or "").strip()

        if not cleaned_sso and not cleaned_cookie and not cleaned_mssv:
            raise ValueError(
                "Vui lòng nhập MSSV + Mật khẩu cổng sinh viên TDTU (hoặc dán Link SSO / Cookie)."
            )

        with self._lock:
            self._cookie_jar.clear()
            self._raw_cookie = cleaned_cookie
            self._portal_meta = {}

            # Path 1: Manual SSO link from stdportal -> dkmh.tdtu.edu.vn (optional fallback)
            if cleaned_sso:
                parsed = urllib.parse.urlparse(cleaned_sso)
                if parsed.scheme not in ("http", "https") or "tdtu.edu.vn" not in (parsed.hostname or "").lower():
                    raise ValueError("Link SSO phải thuộc tên miền *.tdtu.edu.vn (vd: https://dkmh.tdtu.edu.vn/default.aspx?go=home&Token=...).")
                try:
                    status, html = self._fetch_text(cleaned_sso, method="GET")
                except urllib.error.URLError as exc:
                    raise RuntimeError(f"Không thể kết nối tới cổng dkmh.tdtu.edu.vn: {exc.reason}") from exc

                if status >= 400:
                    raise RuntimeError(f"Cổng dkmh.tdtu.edu.vn trả về lỗi HTTP {status}.")

                meta = parse_tdtu_portal_html(html)
                if not meta["logged_in_banner"]:
                    raise RuntimeError(
                        "Token SSO đã hết hạn hoặc không hợp lệ. Bạn chỉ cần nhập trực tiếp MSSV + Mật khẩu để hệ thống tự động lấy Token mới nhất."
                    )

                self._portal_meta = meta
                self._profile = StudentProfile(
                    mssv=meta["mssv"] or cleaned_mssv or "TDTU-SSO",
                    full_name=meta["full_name"] or f"Sinh viên TDTU ({meta['mssv'] or cleaned_mssv})",
                    faculty=meta["faculty"],
                    semester=meta["semester"],
                    mode=self.mode,
                )
                return self._profile

            # Path 2: Session Cookie (ASP.NET_SessionId)
            if cleaned_cookie:
                self._profile = StudentProfile(
                    mssv=cleaned_mssv or "TDTU-COOKIE",
                    full_name=f"Phiên Cookie TDTU ({cleaned_mssv or 'Đã xác thực'})",
                    faculty="Đại học Tôn Đức Thắng (Live Mode)",
                    semester="Đợt ĐKMH hiện tại (TDTU Live)",
                    mode=self.mode,
                )
                return self._profile

            # Path 3 (Primary — 100% Automatic): MSSV + Password -> stdportal.tdtu.edu.vn -> auto SSO -> dkmh.tdtu.edu.vn
            if not password:
                raise ValueError("Vui lòng nhập mật khẩu cổng sinh viên TDTU.")

            base_url = self._config["base_url"].rstrip("/")
            login_url = base_url + "/" + self._config["login_path"].lstrip("/")

            try:
                # Step 1: GET stdportal login page to obtain __RequestVerificationToken & anti-forgery cookie
                _, login_page_html = self._fetch_text(base_url + "/", method="GET")
                anti_forgery = parse_stdportal_login_token(login_page_html)

                # Step 2: POST credentials to /Login/SignIn?ReturnURL=
                form_payload = {
                    self._config.get("mssv_field", "user"): cleaned_mssv,
                    self._config.get("password_field", "pass"): password,
                }
                if anti_forgery:
                    form_payload["__RequestVerificationToken"] = anti_forgery

                signin_url = f"{login_url}?ReturnURL=" if "?" not in login_url else login_url
                status, signin_raw = self._fetch_text(
                    signin_url,
                    method="POST",
                    form_data=form_payload,
                    extra_headers={
                        "X-Requested-With": "XMLHttpRequest",
                        "Referer": base_url + "/",
                        "Origin": base_url,
                        "Accept": "application/json, text/javascript, */*; q=0.01",
                    },
                )
                if status >= 400:
                    raise RuntimeError(f"Cổng stdportal.tdtu.edu.vn trả về lỗi HTTP {status}.")
            except urllib.error.HTTPError as exc:
                if exc.code == 429:
                    raise RuntimeError("Cổng TDTU báo thao tác quá nhanh (HTTP 429). Vui lòng đợi vài giây rồi thử lại.") from exc
                raise RuntimeError(f"Lỗi đăng nhập cổng TDTU (HTTP {exc.code}).") from exc
            except urllib.error.URLError as exc:
                raise RuntimeError(f"Không thể kết nối tới cổng stdportal.tdtu.edu.vn: {exc.reason}") from exc

            # Parse stdportal JSON response
            try:
                signin_json = json.loads(signin_raw)
            except json.JSONDecodeError:
                signin_json = {}

            res_code = str(signin_json.get("result", "")).strip().lower()
            if res_code == "fail":
                raise ValueError("Sai MSSV hoặc mật khẩu cổng sinh viên TDTU! Vui lòng kiểm tra lại.")
            if res_code == "t":
                raise RuntimeError("Tài khoản đã bị khóa do đã tốt nghiệp.")
            if res_code == "*":
                raise RuntimeError("Tài khoản đã bị khóa do đã thôi học.")
            if res_code in ("chualamcamketgiaothong", "chualamcamketmatuy", "chuathuchienshcd"):
                raise RuntimeError(
                    "Tài khoản của bạn cần hoàn thành cam kết/SHCD trên stdportal.tdtu.edu.vn trước khi vào ĐKMH."
                )

            next_url = urllib.parse.urljoin(base_url + "/", str(signin_json.get("url") or "/"))

            # Step 3: Fetch authenticated stdportal dashboard and automatically extract DKMH SSO link
            dkmh_meta: Dict = {}
            self._stdportal_home_url = next_url
            self._stdportal_html = ""
            try:
                _, portal_html = self._fetch_text(next_url, method="GET")
                self._stdportal_html = portal_html
                auto_sso_url = find_dkmh_sso_link(portal_html, base_url=base_url)
                if auto_sso_url:
                    # Step 4: Automatically follow SSO link into dkmh.tdtu.edu.vn (gets ASP.NET_SessionId)
                    _, dkmh_html = self._fetch_text(auto_sso_url, method="GET", extra_headers={"Referer": next_url})
                    dkmh_meta = parse_tdtu_portal_html(dkmh_html)
                    dkmh_meta["auto_sso_followed"] = True
            except Exception:
                # Portal login still succeeded even if DKMH sub-portal is temporarily closed/unreachable
                dkmh_meta = {"auto_sso_followed": False}

            self._session_password = password
            self._portal_meta = dkmh_meta
            self._profile = StudentProfile(
                mssv=dkmh_meta.get("mssv") or cleaned_mssv,
                full_name=dkmh_meta.get("full_name") or f"Sinh viên TDTU ({cleaned_mssv})",
                faculty=dkmh_meta.get("faculty") or "Đại học Tôn Đức Thắng (Live Mode)",
                semester=dkmh_meta.get("semester") or "Đợt ĐKMH hiện tại (TDTU Live)",
                mode=self.mode,
            )
            return self._profile

    def logout(self) -> None:
        with self._lock:
            self._cookie_jar.clear()
            self._raw_cookie = ""
            self._session_password = ""
            self._profile = None
            self._portal_meta = {}
            self._stdportal_home_url = ""
            self._stdportal_html = ""
            self._dky_cache = None
            self._dky_cache_ts = 0.0

    def get_profile(self) -> Optional[StudentProfile]:
        with self._lock:
            return self._profile

    def _parse_courses(self, data: Dict) -> List[Course]:
        items = data.get("courses") or data.get("data") or []
        courses: List[Course] = []
        for item in items:
            sections: List[Section] = []
            for sec in item.get("sections", []):
                slots = [
                    TimeSlot(
                        day=int(sl["day"]),
                        shift=int(sl["shift"]),
                        room=str(sl.get("room", "")),
                        kind=str(sl.get("kind", "LT")),
                    )
                    for sl in sec.get("slots", [])
                ]
                sections.append(
                    Section(
                        section_id=str(sec["section_id"]),
                        course_code=str(item["code"]),
                        course_name=str(item["name"]),
                        credits=int(item.get("credits", 3)),
                        group_id=str(sec.get("group_id", "01")),
                        lab_id=sec.get("lab_id"),
                        lecturer=str(sec.get("lecturer", "")),
                        capacity=int(sec.get("capacity", 40)),
                        enrolled=int(sec.get("enrolled", 0)),
                        slots=slots,
                    )
                )
            courses.append(
                Course(
                    code=str(item["code"]),
                    name=str(item["name"]),
                    credits=int(item.get("credits", 3)),
                    faculty=str(item.get("faculty", "TDTU")),
                    has_lab=bool(item.get("has_lab", False)),
                    sections=sections,
                )
            )
        return courses

    def _dky_url(self) -> str:
        path = self._portal_meta.get("menus", {}).get("register") or self._config.get("courses_path", "/default.aspx?go=dky")
        return urllib.parse.urljoin(self._config["dkmh_base_url"].rstrip("/") + "/", path)

    def _fetch_dky_state(self, force: bool = False) -> Dict:
        now = time.monotonic()
        if not force and self._dky_cache is not None and (now - self._dky_cache_ts) < 3.0:
            return self._dky_cache
        url = self._dky_url()
        _, html = self._fetch_text(url, method="GET")
        stripped = html.lstrip()
        if stripped.startswith("{") or stripped.startswith("["):
            data = json.loads(html)
            res = {"is_json": True, "courses": self._parse_courses(data), "portal_closed": False}
            self._dky_cache = res
            self._dky_cache_ts = time.monotonic()
            return res
        parsed = parse_tdtu_dky_page_html(html)
        parsed["is_json"] = False
        parsed["url"] = url
        low_html = (html or "").lower()
        closed_phrases = (
            "ngoài thời gian đăng ký",
            "hết hạn đăng ký",
            "đã kết thúc đợt",
            "chưa đến thời gian đăng ký",
            "không trong thời gian đăng ký",
            "đóng cổng đăng ký",
        )
        portal_closed = (len(parsed.get("courses", [])) == 0) and (
            any(p in low_html for p in closed_phrases) or not parsed.get("register_btn")
        )
        parsed["portal_closed"] = portal_closed
        if portal_closed:
            self._portal_meta["registration_open"] = False
        elif parsed.get("courses"):
            self._portal_meta["registration_open"] = True
        self._dky_cache = parsed
        self._dky_cache_ts = time.monotonic()
        return parsed

    def list_courses(self, query: str = "", force: bool = False) -> List[Course]:
        with self._lock:
            if not self._profile:
                return []
            if not force and self._portal_meta and not self._portal_meta.get("registration_open", True):
                raise RuntimeError(
                    "Đã kết nối thành công cổng dkmh.tdtu.edu.vn, nhưng hiện tại TDTU đang NGOÀI đợt mở Đăng ký môn học "
                    "(đã hết hạn hoặc chưa mở đợt). Khi trường mở đợt ĐKMH, danh sách môn sẽ tự động hiện tại đây."
                )
            try:
                dky = self._fetch_dky_state(force=force)
                if dky.get("portal_closed"):
                    raise RuntimeError(
                        "⛔ Đợt ĐKMH trên cổng dkmh.tdtu.edu.vn hiện đã HẾT HẠN hoặc đóng cổng (0 lớp đang mở)."
                    )
                courses = dky.get("courses", [])
                q = (query or "").strip().lower()
                if q:
                    courses = [
                        c for c in courses if q in c.code.lower() or q in c.name.lower() or q in c.faculty.lower()
                    ]
                return courses
            except RuntimeError:
                raise
            except Exception as exc:
                raise RuntimeError(
                    f"Không lấy được danh sách môn từ cổng TDTU Live ({exc}). "
                    "Kiểm tra xem đợt ĐKMH đang mở hay chưa và đối chiếu URL trong Cấu hình Live."
                ) from exc

    def get_registered(self) -> List[Section]:
        with self._lock:
            if not self._profile:
                return []
            # When ĐKMH portal is open, the live checked rows on default.aspx?go=dky are the exact source of truth
            if self._portal_meta.get("registration_open"):
                try:
                    dky = self._fetch_dky_state()
                    if not dky.get("is_json"):
                        checked_set = set(dky.get("checked_section_ids", []))
                        enrolled_secs: List[Section] = []
                        for c in dky.get("courses", []):
                            for s in c.sections:
                                if s.section_id in checked_set:
                                    enrolled_secs.append(s)
                        if enrolled_secs:
                            return enrolled_secs
                except Exception:
                    pass
            try:
                path = self._portal_meta.get("menus", {}).get("enrolled") or self._config["registered_path"]
                url = urllib.parse.urljoin(self._config["dkmh_base_url"].rstrip("/") + "/", path)
                _, raw = self._fetch_text(url, method="GET")
                stripped = raw.lstrip()
                if stripped.startswith("{") or stripped.startswith("["):
                    data = json.loads(raw)
                    items = data.get("registered") or data.get("data") or []
                    sections: List[Section] = []
                    for sec in items:
                        slots = [
                            TimeSlot(day=int(sl["day"]), shift=int(sl["shift"]), room=str(sl.get("room", "")), kind=str(sl.get("kind", "LT")))
                            for sl in sec.get("slots", [])
                        ]
                        sections.append(
                            Section(
                                section_id=str(sec["section_id"]),
                                course_code=str(sec["course_code"]),
                                course_name=str(sec.get("course_name", sec["course_code"])),
                                credits=int(sec.get("credits", 3)),
                                group_id=str(sec.get("group_id", "01")),
                                lab_id=sec.get("lab_id"),
                                lecturer=str(sec.get("lecturer", "")),
                                capacity=int(sec.get("capacity", 40)),
                                enrolled=int(sec.get("enrolled", 0)),
                                slots=slots,
                            )
                        )
                    return sections
                return parse_tdtu_enrolled_html(raw)
            except Exception:
                return []

    def diagnose_live_connection(self) -> Dict:
        """Run a comprehensive pre-flight health check against TDTU portals."""
        checks: List[Dict] = []

        # 1. Check stdportal.tdtu.edu.vn reachability + anti-forgery token
        base_url = self._config["base_url"].rstrip("/")
        try:
            st, html = self._fetch_text(base_url + "/", method="GET")
            has_token = bool(parse_stdportal_login_token(html)) or (self._profile is not None)
            checks.append(
                {
                    "name": "Cổng sinh viên (stdportal.tdtu.edu.vn)",
                    "ok": st == 200,
                    "detail": f"HTTP {st} • {'Sẵn sàng đăng nhập tự động' if has_token else 'Đã kết nối'}",
                }
            )
        except Exception as exc:
            checks.append(
                {
                    "name": "Cổng sinh viên (stdportal.tdtu.edu.vn)",
                    "ok": False,
                    "detail": f"Lỗi kết nối: {exc}",
                }
            )

        # 2. Check active session & cookies
        with self._lock:
            has_profile = self._profile is not None
            cookie_names = [c.name for c in self._cookie_jar]
            has_aspnet = any("session" in c.lower() for c in cookie_names) or bool(self._raw_cookie)
            checks.append(
                {
                    "name": "Phiên đăng nhập & Cookie bảo mật",
                    "ok": has_profile and has_aspnet,
                    "detail": (
                        f"Đã xác thực ({self._profile.mssv}) • {len(cookie_names)} cookie đang hoạt động"
                        if has_profile
                        else "Chưa đăng nhập TDTU Live"
                    ),
                }
            )

            # 3. Check dkmh.tdtu.edu.vn registration window status
            reg_open = bool(self._portal_meta.get("registration_open"))
            menus = list(self._portal_meta.get("menus", {}).keys())
            checks.append(
                {
                    "name": "Cổng ĐKMH (dkmh.tdtu.edu.vn)",
                    "ok": has_profile,
                    "detail": (
                        f"ĐANG MỞ ĐỢT ĐKMH! Menu: {', '.join(menus)}"
                        if reg_open
                        else f"Đã kết nối, hiện NGOÀI đợt mở ĐKMH • Menu khả dụng: {', '.join(menus) or 'chưa quét'}"
                    ),
                }
            )

        all_ok = all(c["ok"] for c in checks)
        return {
            "ready": all_ok and bool(self._portal_meta.get("registration_open")),
            "connected": all_ok,
            "checks": checks,
        }

    def _fetch_image_data_uri(self, img_src: str, referer: str) -> str:
        """Fetch CAPTCHA image using the active CookieJar session and return as Base64 data URI."""
        img_url = urllib.parse.urljoin(referer, img_src)
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Referer": referer,
        }
        if self._raw_cookie:
            headers["Cookie"] = self._raw_cookie
        req = urllib.request.Request(img_url, headers=headers, method="GET")
        timeout = int(self._config.get("timeout_seconds", 12))
        with self._opener.open(req, timeout=timeout) as resp:
            ctype = resp.headers.get("Content-Type", "image/png").split(";")[0].strip() or "image/png"
            b64 = base64.b64encode(resp.read()).decode("ascii")
            return f"data:{ctype};base64,{b64}"

    def register_section(self, section_id: str, verification: Optional[Dict] = None) -> RegistrationResult:
        with self._lock:
            if not self._profile:
                return RegistrationResult(False, "AUTH_REQUIRED", "Chưa đăng nhập cổng TDTU Live.")
            try:
                dky = self._fetch_dky_state()
                if dky.get("is_json"):
                    data = self._request_json(
                        self._config["dkmh_base_url"],
                        self._config["register_path"],
                        method="POST",
                        payload={"section_id": section_id},
                    )
                    ok = bool(data.get("success"))
                    return RegistrationResult(ok, str(data.get("code", "OK" if ok else "ERROR")), str(data.get("message", "")))

                cb_map = dky.get("checkbox_map", {})
                if section_id not in cb_map:
                    return RegistrationResult(False, "ERROR", f"Không tìm thấy ô chọn cho lớp {section_id} trên cổng dkmh.tdtu.edu.vn.")

                # Check live seat capacity before submitting
                target_sec: Optional[Section] = None
                for c in dky.get("courses", []):
                    for s in c.sections:
                        if s.section_id == section_id:
                            target_sec = s
                            break
                if target_sec and target_sec.is_full:
                    return RegistrationResult(
                        False,
                        "FULL",
                        f"Lớp {section_id} đã đầy ({target_sec.enrolled}/{target_sec.capacity}).",
                        target_sec,
                    )

                if section_id in dky.get("checked_section_ids", []):
                    return RegistrationResult(True, "ALREADY_REGISTERED", f"Lớp {section_id} đã được chọn sẵn trên cổng TDTU.", target_sec)

                # Check if portal requires ANY CAPTCHA (always manual) and/or password confirmation (auto-filled from RAM session if available)
                needs_captcha = bool(dky.get("captcha_field") or dky.get("captcha_detected"))
                needs_password = bool(dky.get("password_confirm_field"))
                ver = verification or {}
                resolved_password = str(ver.get("confirm_password", "")) or self._session_password
                missing_captcha = needs_captcha and not str(ver.get("captcha_text", "")).strip()
                missing_password = needs_password and not resolved_password.strip()

                if missing_captcha or missing_password:
                    captcha_data_uri = ""
                    if missing_captcha and dky.get("captcha_img_src"):
                        try:
                            captcha_data_uri = self._fetch_image_data_uri(dky["captcha_img_src"], dky["url"])
                        except Exception:
                            captcha_data_uri = ""
                    cap_label = dky.get("captcha_summary") or "CAPTCHA"
                    return RegistrationResult(
                        False,
                        "VERIFICATION_REQUIRED",
                        f"Phát hiện {cap_label} trên cổng TDTU — vui lòng xác minh thủ công để tiếp tục."
                        if missing_captcha
                        else "Cổng TDTU yêu cầu xác nhận lại mật khẩu để hoàn tất đăng ký.",
                        target_sec,
                        challenge={
                            "section_id": section_id,
                            "needs_captcha": missing_captcha,
                            "captcha_type": cap_label,
                            "captcha_image": captcha_data_uri,
                            "portal_url": dky.get("url", ""),
                            "needs_password": missing_password,
                        },
                    )

                # Build real ASP.NET WebForms POST payload: hidden inputs + agreement checkboxes + all existing checked + target checkbox + verification + 'Đăng ký' PostBack/button
                post_url = urllib.parse.urljoin(dky["url"], dky.get("form_action") or dky["url"])
                selected_sids = list(dict.fromkeys(list(dky.get("checked_section_ids", [])) + [section_id]))

                form_data: Dict[str, str] = dict(dky.get("hidden_inputs", {}))
                for pcb in dky.get("page_checkboxes", []):
                    form_data[pcb["name"]] = pcb["value"]
                for sid in selected_sids:
                    cb = cb_map.get(sid)
                    if cb:
                        form_data[cb["name"]] = cb["value"]

                if dky.get("captcha_field"):
                    form_data[dky["captcha_field"]] = str(ver.get("captcha_text", "")).strip()
                if dky.get("password_confirm_field"):
                    form_data[dky["password_confirm_field"]] = resolved_password

                reg_pb = dky.get("register_postback")
                reg_btn = dky.get("register_btn")
                if reg_pb:
                    form_data["__EVENTTARGET"] = reg_pb
                    form_data["__EVENTARGUMENT"] = ""
                elif reg_btn:
                    form_data[reg_btn[0]] = reg_btn[1]

                _, resp_html = self._fetch_text(
                    post_url,
                    method="POST",
                    form_data=form_data,
                    extra_headers={"Referer": dky["url"]},
                )
                after = parse_tdtu_dky_page_html(resp_html)

                # Step 2: Auto-confirm TDTU's #confirm_pass / 'Xác nhận' modal (ctl00$btnYes_Confirm) when NO CAPTCHA is required
                if after.get("confirm_btn") and not after.get("captcha_detected") and section_id not in after.get("checked_section_ids", []):
                    confirm_url = urllib.parse.urljoin(dky["url"], after.get("form_action") or post_url)
                    confirm_form: Dict[str, str] = dict(after.get("hidden_inputs", {}))
                    confirm_form["__EVENTTARGET"] = ""
                    confirm_form["__EVENTARGUMENT"] = ""
                    for pcb in after.get("page_checkboxes", []):
                        confirm_form[pcb["name"]] = pcb["value"]
                    after_cb_map = after.get("checkbox_map") or cb_map
                    for sid in selected_sids:
                        cb = after_cb_map.get(sid) or cb_map.get(sid)
                        if cb:
                            confirm_form[cb["name"]] = cb["value"]
                    if after.get("password_confirm_field") and resolved_password:
                        confirm_form[after["password_confirm_field"]] = resolved_password
                    cbtn = after["confirm_btn"]
                    confirm_form[cbtn[0]] = cbtn[1]
                    _, resp_html = self._fetch_text(
                        confirm_url,
                        method="POST",
                        form_data=confirm_form,
                        extra_headers={"Referer": post_url},
                    )
                    after = parse_tdtu_dky_page_html(resp_html)

                # If response page didn't render the course table, force-verify live state from go=dky
                if not after.get("courses"):
                    after = self._fetch_dky_state(force=True)
                else:
                    after["is_json"] = False
                    after["url"] = dky["url"]
                    self._dky_cache = after
                    self._dky_cache_ts = time.monotonic()

                if section_id in after.get("checked_section_ids", []):
                    return RegistrationResult(True, "OK", f"Đăng ký thành công lớp {section_id} trên dkmh.tdtu.edu.vn!", target_sec)

                portal_alert = extract_tdtu_alert_message(resp_html)
                low_resp = (portal_alert + " " + resp_html).lower()
                if "captcha" in low_resp or "mã bảo mật" in low_resp or "mã xác nhận" in low_resp:
                    return RegistrationResult(False, "ERROR", portal_alert or "Mã CAPTCHA không chính xác, vui lòng thử lại.", target_sec)
                if "đầy" in low_resp or "hết chỗ" in low_resp:
                    return RegistrationResult(False, "FULL", portal_alert or f"Lớp {section_id} vừa hết chỗ trên cổng TDTU.", target_sec)
                if "trùng" in low_resp:
                    return RegistrationResult(False, "CONFLICT", portal_alert or f"Cổng TDTU báo trùng môn hoặc trùng lịch cho lớp {section_id}.", target_sec)
                return RegistrationResult(
                    False,
                    "ERROR",
                    portal_alert or f"Cổng TDTU chưa xác nhận đăng ký lớp {section_id}.",
                    target_sec,
                )
            except Exception as exc:
                return RegistrationResult(False, "ERROR", f"Lỗi gửi lệnh đăng ký tới TDTU Live: {exc}")

    def register_batch(self, section_ids: List[str], verification: Optional[Dict] = None) -> Dict:
        """Scan full live TDTU dky page, submit all requested sections atomically in ONE POST, auto-confirm, and verify."""
        with self._lock:
            if not self._profile:
                return {"success": False, "registered": [], "failed": [{"section_id": s, "message": "Chưa đăng nhập TDTU Live."} for s in section_ids], "message": "Chưa đăng nhập TDTU Live."}
            if not section_ids:
                return {"success": False, "registered": [], "failed": [], "message": "Chưa chọn nhóm lớp nào."}
            try:
                dky = self._fetch_dky_state(force=True)
                if dky.get("is_json"):
                    reg_ok: List[str] = []
                    failed_list: List[Dict] = []
                    for sid in section_ids:
                        r = self.register_section(sid, verification=verification)
                        if r.success:
                            reg_ok.append(sid)
                        else:
                            failed_list.append({"section_id": sid, "code": r.code, "message": r.message})
                    return {"success": len(reg_ok) == len(section_ids), "registered": reg_ok, "failed": failed_list, "message": f"Đăng ký thành công {len(reg_ok)}/{len(section_ids)} nhóm."}

                cb_map = dky.get("checkbox_map", {})
                sec_lookup: Dict[str, Section] = {}
                for c in dky.get("courses", []):
                    for s in c.sections:
                        sec_lookup[s.section_id] = s

                already_checked = set(dky.get("checked_section_ids", []))
                to_submit: List[str] = []
                reg_ok = []
                failed_list = []

                for sid in section_ids:
                    if sid in already_checked:
                        reg_ok.append(sid)
                    elif sid not in cb_map:
                        failed_list.append({"section_id": sid, "code": "NOT_FOUND", "message": "Không còn trên cổng TDTU (đã đóng/hết hạn)."})
                    elif sid in sec_lookup and sec_lookup[sid].is_full:
                        s = sec_lookup[sid]
                        failed_list.append({"section_id": sid, "code": "FULL", "message": f"Đã hết chỗ ({s.enrolled}/{s.capacity})."})
                    else:
                        to_submit.append(sid)

                if not to_submit:
                    return {
                        "success": len(reg_ok) > 0 and not failed_list,
                        "registered": reg_ok,
                        "failed": failed_list,
                        "message": f"Đã có {len(reg_ok)} nhóm đăng ký sẵn; {len(failed_list)} nhóm không khả dụng.",
                    }

                needs_captcha = bool(dky.get("captcha_field") or dky.get("captcha_detected"))
                needs_password = bool(dky.get("password_confirm_field"))
                ver = verification or {}
                resolved_password = str(ver.get("confirm_password", "")) or self._session_password
                missing_captcha = needs_captcha and not str(ver.get("captcha_text", "")).strip()
                missing_password = needs_password and not resolved_password.strip()

                if missing_captcha or missing_password:
                    captcha_data_uri = ""
                    if missing_captcha and dky.get("captcha_img_src"):
                        try:
                            captcha_data_uri = self._fetch_image_data_uri(dky["captcha_img_src"], dky["url"])
                        except Exception:
                            captcha_data_uri = ""
                    cap_label = dky.get("captcha_summary") or "CAPTCHA"
                    return {
                        "success": False,
                        "needs_verification": True,
                        "challenge": {
                            "section_id": to_submit[0],
                            "needs_captcha": missing_captcha,
                            "captcha_type": cap_label,
                            "captcha_image": captcha_data_uri,
                            "portal_url": dky.get("url", ""),
                            "needs_password": missing_password,
                        },
                        "registered": reg_ok,
                        "failed": failed_list,
                        "message": f"Cổng TDTU yêu cầu xác minh {cap_label} trước khi đăng ký.",
                    }

                post_url = urllib.parse.urljoin(dky["url"], dky.get("form_action") or dky["url"])
                selected_sids = list(dict.fromkeys(list(already_checked) + list(to_submit)))

                form_data: Dict[str, str] = dict(dky.get("hidden_inputs", {}))
                for pcb in dky.get("page_checkboxes", []):
                    form_data[pcb["name"]] = pcb["value"]
                for sid in selected_sids:
                    cb = cb_map.get(sid)
                    if cb:
                        form_data[cb["name"]] = cb["value"]
                if dky.get("captcha_field"):
                    form_data[dky["captcha_field"]] = str(ver.get("captcha_text", "")).strip()
                if dky.get("password_confirm_field"):
                    form_data[dky["password_confirm_field"]] = resolved_password

                reg_pb = dky.get("register_postback")
                reg_btn = dky.get("register_btn")
                if reg_pb:
                    form_data["__EVENTTARGET"] = reg_pb
                    form_data["__EVENTARGUMENT"] = ""
                elif reg_btn:
                    form_data[reg_btn[0]] = reg_btn[1]

                _, resp_html = self._fetch_text(
                    post_url,
                    method="POST",
                    form_data=form_data,
                    extra_headers={"Referer": dky["url"]},
                )
                after = parse_tdtu_dky_page_html(resp_html)

                # Step 2: Auto-confirm TDTU's #confirm_pass / 'Xác nhận' modal (ctl00$btnYes_Confirm) when NO CAPTCHA is present
                already_after = set(after.get("checked_section_ids", []))
                if after.get("confirm_btn") and not after.get("captcha_detected") and not all(s in already_after for s in to_submit):
                    confirm_url = urllib.parse.urljoin(dky["url"], after.get("form_action") or post_url)
                    confirm_form: Dict[str, str] = dict(after.get("hidden_inputs", {}))
                    confirm_form["__EVENTTARGET"] = ""
                    confirm_form["__EVENTARGUMENT"] = ""
                    for pcb in after.get("page_checkboxes", []):
                        confirm_form[pcb["name"]] = pcb["value"]
                    after_cb_map = after.get("checkbox_map") or cb_map
                    for sid in selected_sids:
                        cb = after_cb_map.get(sid) or cb_map.get(sid)
                        if cb:
                            confirm_form[cb["name"]] = cb["value"]
                    if after.get("password_confirm_field") and resolved_password:
                        confirm_form[after["password_confirm_field"]] = resolved_password
                    cbtn = after["confirm_btn"]
                    confirm_form[cbtn[0]] = cbtn[1]
                    _, resp_html = self._fetch_text(
                        confirm_url,
                        method="POST",
                        form_data=confirm_form,
                        extra_headers={"Referer": post_url},
                    )
                    after = parse_tdtu_dky_page_html(resp_html)

                if not after.get("courses"):
                    after = self._fetch_dky_state(force=True)
                else:
                    after["is_json"] = False
                    after["url"] = dky["url"]
                    self._dky_cache = after
                    self._dky_cache_ts = time.monotonic()

                now_checked = set(after.get("checked_section_ids", []))
                portal_alert = extract_tdtu_alert_message(resp_html)
                for sid in to_submit:
                    if sid in now_checked:
                        reg_ok.append(sid)
                    else:
                        failed_list.append({
                            "section_id": sid,
                            "code": "REJECTED",
                            "message": portal_alert or "Cổng TDTU chưa xác nhận (có thể trùng môn/lịch hoặc vừa hết chỗ).",
                        })

                return {
                    "success": len(failed_list) == 0 and len(reg_ok) > 0,
                    "registered": reg_ok,
                    "failed": failed_list,
                    "portal_alert": portal_alert,
                    "message": (
                        f"Đăng ký & xác nhận thành công {len(reg_ok)}/{len(section_ids)} nhóm trên cổng TDTU!"
                        if not failed_list
                        else f"Thành công {len(reg_ok)}/{len(section_ids)} nhóm. {portal_alert or ''}".strip()
                    ),
                }
            except Exception as exc:
                return {"success": False, "registered": [], "failed": [{"section_id": s, "message": str(exc)} for s in section_ids], "message": f"Lỗi gửi lệnh đăng ký: {exc}"}

    def drop_section(self, section_id: str) -> RegistrationResult:
        with self._lock:
            if not self._profile:
                return RegistrationResult(False, "AUTH_REQUIRED", "Chưa đăng nhập cổng TDTU Live.")
            try:
                dky = self._fetch_dky_state()
                if dky.get("is_json"):
                    data = self._request_json(
                        self._config["dkmh_base_url"],
                        self._config["drop_path"],
                        method="POST",
                        payload={"section_id": section_id},
                    )
                    ok = bool(data.get("success"))
                    return RegistrationResult(ok, str(data.get("code", "OK" if ok else "ERROR")), str(data.get("message", "")))

                cb_map = dky.get("checkbox_map", {})
                if section_id not in cb_map:
                    return RegistrationResult(False, "ERROR", f"Không tìm thấy lớp {section_id} trên trang ĐKMH để hủy.")

                # Keep all OTHER checked sections + agreement checkboxes, omit target section_id, and submit 'Đăng ký' PostBack
                post_url = urllib.parse.urljoin(dky["url"], dky.get("form_action") or dky["url"])
                keep_sids = [sid for sid in dky.get("checked_section_ids", []) if sid != section_id]

                form_data: Dict[str, str] = dict(dky.get("hidden_inputs", {}))
                for pcb in dky.get("page_checkboxes", []):
                    form_data[pcb["name"]] = pcb["value"]
                for sid in keep_sids:
                    cb = cb_map.get(sid)
                    if cb:
                        form_data[cb["name"]] = cb["value"]
                if dky.get("password_confirm_field") and self._session_password:
                    form_data[dky["password_confirm_field"]] = self._session_password

                reg_pb = dky.get("register_postback")
                reg_btn = dky.get("register_btn")
                if reg_pb:
                    form_data["__EVENTTARGET"] = reg_pb
                    form_data["__EVENTARGUMENT"] = ""
                elif reg_btn:
                    form_data[reg_btn[0]] = reg_btn[1]

                _, resp_html = self._fetch_text(
                    post_url,
                    method="POST",
                    form_data=form_data,
                    extra_headers={"Referer": dky["url"]},
                )
                after = parse_tdtu_dky_page_html(resp_html)

                if after.get("confirm_btn") and not after.get("captcha_detected") and section_id in after.get("checked_section_ids", []):
                    confirm_url = urllib.parse.urljoin(dky["url"], after.get("form_action") or post_url)
                    confirm_form: Dict[str, str] = dict(after.get("hidden_inputs", {}))
                    confirm_form["__EVENTTARGET"] = ""
                    confirm_form["__EVENTARGUMENT"] = ""
                    for pcb in after.get("page_checkboxes", []):
                        confirm_form[pcb["name"]] = pcb["value"]
                    after_cb_map = after.get("checkbox_map") or cb_map
                    for sid in keep_sids:
                        cb = after_cb_map.get(sid) or cb_map.get(sid)
                        if cb:
                            confirm_form[cb["name"]] = cb["value"]
                    if after.get("password_confirm_field") and self._session_password:
                        confirm_form[after["password_confirm_field"]] = self._session_password
                    cbtn = after["confirm_btn"]
                    confirm_form[cbtn[0]] = cbtn[1]
                    _, resp_html = self._fetch_text(
                        confirm_url,
                        method="POST",
                        form_data=confirm_form,
                        extra_headers={"Referer": post_url},
                    )
                    after = parse_tdtu_dky_page_html(resp_html)

                if not after.get("courses"):
                    after = self._fetch_dky_state(force=True)
                else:
                    after["is_json"] = False
                    after["url"] = dky["url"]
                    self._dky_cache = after
                    self._dky_cache_ts = time.monotonic()

                if section_id not in after.get("checked_section_ids", []):
                    return RegistrationResult(True, "OK", f"Đã hủy lớp {section_id} thành công trên dkmh.tdtu.edu.vn!")
                portal_alert = extract_tdtu_alert_message(resp_html)
                return RegistrationResult(False, "ERROR", portal_alert or f"Không thể hủy lớp {section_id} trên cổng TDTU.")
            except Exception as exc:
                return RegistrationResult(False, "ERROR", f"Lỗi hủy môn trên TDTU Live: {exc}")

    def fetch_study_plan(self) -> List[Dict]:
        """Fetch the student's approved KHHT (Study Plan) courses from dkmh.tdtu.edu.vn."""
        with self._lock:
            if not self._profile:
                return []
            sp_href = self._portal_meta.get("menus", {}).get("study_plan")
            if not sp_href:
                return []
            url = urllib.parse.urljoin(self._config["dkmh_base_url"].rstrip("/") + "/", sp_href)
            try:
                _, html = self._fetch_text(url, method="GET")
                return parse_tdtu_study_plan_html(html)
            except Exception:
                return []

    def check_registration_portal(self, snapshot_dir: Optional[str] = None) -> Dict:
        """Re-check dkmh.tdtu.edu.vn home page to see if the ĐKMH menu has opened.

        If open, fetches the registration page and saves an HTML snapshot (without credentials)
        so the exact WebForms fields can be mapped immediately.
        """
        with self._lock:
            if not self._profile:
                raise ValueError("Vui lòng đăng nhập chế độ TDTU Live trước khi kiểm tra cổng.")

            home_url = urllib.parse.urljoin(
                self._config["dkmh_base_url"].rstrip("/") + "/",
                self._config.get("home_path", "/default.aspx?go=home"),
            )
            try:
                _, html = self._fetch_text(home_url, method="GET")
            except urllib.error.URLError as exc:
                raise RuntimeError(f"Không thể kết nối dkmh.tdtu.edu.vn: {exc.reason}") from exc

            meta = parse_tdtu_portal_html(html)
            if meta["logged_in_banner"]:
                self._portal_meta.update(meta)

            snapshot_saved: Optional[str] = None
            reg_href = meta.get("menus", {}).get("register")
            if meta.get("registration_open") and reg_href and snapshot_dir:
                try:
                    reg_url = urllib.parse.urljoin(self._config["dkmh_base_url"].rstrip("/") + "/", reg_href)
                    _, reg_html = self._fetch_text(reg_url, method="GET")
                    os.makedirs(snapshot_dir, exist_ok=True)
                    snap_path = os.path.join(snapshot_dir, "dkmh_live_snapshot.html")
                    with open(snap_path, "w", encoding="utf-8") as f:
                        f.write(reg_html)
                    snapshot_saved = snap_path
                except Exception:
                    snapshot_saved = None

            return {
                "registration_open": bool(meta.get("registration_open")),
                "semester": meta.get("semester", ""),
                "menus": meta.get("menus", {}),
                "snapshot_saved": snapshot_saved,
                "message": (
                    "CỔNG ĐKMH ĐÃ MỞ! Đã phát hiện mục Đăng ký môn học."
                    + (f" Đã lưu mẫu HTML tại {snapshot_saved}." if snapshot_saved else "")
                    if meta.get("registration_open")
                    else "Cổng dkmh.tdtu.edu.vn vẫn đang NGOÀI đợt mở Đăng ký môn học."
                ),
            }


def find_thongbao_url(html: str, base_url: str = "https://stdportal.tdtu.edu.vn") -> Optional[str]:
    """Discover the 'Thông báo' (Announcements) link inside authenticated stdportal.tdtu.edu.vn HTML."""
    parser = _TDTUHtmlInspector()
    parser.feed(html or "")

    # Pass 1: Direct thongbao subdomain or explicit thongbao/notification path
    for href, label in parser.links:
        low_href = href.lower()
        if any(tok in low_href for tok in ("thongbao.tdtu.edu.vn", "/thongbao", "notification", "studentnews.tdtu.edu.vn")):
            return urllib.parse.urljoin(base_url.rstrip("/") + "/", href)

    # Pass 2: Link text matching "Thông báo" / "Notification"
    for href, label in parser.links:
        low_label = label.lower().strip()
        if ("thông báo" in low_label or "notification" in low_label) and href and not href.startswith("#") and not href.lower().startswith("javascript:"):
            return urllib.parse.urljoin(base_url.rstrip("/") + "/", href)

    # Pass 3: Regex scan for thongbao.tdtu.edu.vn SSO redirect URL in scripts/onclick
    m = re.search(r"https?://thongbao\.tdtu\.edu\.vn[^\s\"'<>]+", html or "", re.IGNORECASE)
    if m:
        return m.group(0).replace("&amp;", "&")
    return None


def parse_tdtu_news_html(html: str, base_url: str, source_label: str) -> List[Dict]:
    """Extract real announcement items (title, optional date, link) from authenticated TDTU student portal."""
    parser = _TDTUHtmlInspector()
    parser.feed(html or "")

    priority_keywords = (
        "đăng ký môn học",
        "đkmh",
        "kế hoạch học tập",
        "khht",
        "thời khóa biểu",
        "lịch thi",
        "học kỳ",
        "học phí",
        "nhắc nhở",
        "khẩn",
        "quan trọng",
    )
    ignore_labels = {
        "trang chủ",
        "xem thêm",
        "xem chi tiết",
        "đăng nhập",
        "đăng xuất",
        "thoát",
        "liên hệ",
        "tiếng việt",
        "english",
        "thông báo",
        "tất cả thông báo",
    }
    date_re = re.compile(r"\b(\d{1,2}/\d{1,2}/\d{4})\b")

    items: List[Dict] = []
    seen: set[str] = set()
    for href, label in parser.links:
        clean_label = " ".join(label.split()).strip()
        if len(clean_label) < 15 or clean_label.lower() in ignore_labels:
            continue
        if not href or href.startswith("#") or href.lower().startswith("javascript:"):
            continue
        low_href = href.lower()
        # Skip navigation/utility links that are clearly not announcements
        if any(skip in low_href for skip in ("logout", "signout", "setlanguage", "facebook.com", "youtube.com")):
            continue

        full_url = urllib.parse.urljoin(base_url.rstrip("/") + "/", href)
        if full_url in seen:
            continue
        seen.add(full_url)

        date_m = date_re.search(clean_label)
        date_str = date_m.group(1) if date_m else ""
        low = clean_label.lower()
        is_important = any(kw in low for kw in priority_keywords)
        items.append(
            {
                "title": clean_label,
                "date": date_str,
                "url": full_url,
                "source": source_label,
                "important": is_important,
            }
        )

    # Keep chronological/top portal order, while pinning critical ĐKMH/KHHT notices to the top
    items.sort(key=lambda x: (not x["important"],))
    return items[:25]


def fetch_tdtu_announcements(live_adapter: Optional[TDTULiveAdapter] = None, force_refresh: bool = False) -> Dict:
    """Fetch latest announcements directly from the authenticated student's stdportal.tdtu.edu.vn account."""
    if not live_adapter or not live_adapter.get_profile():
        return {
            "items": [],
            "requires_live_login": True,
            "source_url": "https://stdportal.tdtu.edu.vn",
            "message": "Hãy đăng nhập ở chế độ TDTU Live (MSSV + Mật khẩu) để tự động đọc mục Thông báo mới nhất trong Cổng thông tin sinh viên của bạn.",
            "errors": [],
        }

    with live_adapter._lock:
        base_url = live_adapter._config["base_url"].rstrip("/")
        home_url = live_adapter._stdportal_home_url or (base_url + "/")

        errors: List[str] = []
        items: List[Dict] = []
        portal_html = live_adapter._stdportal_html or ""
        thongbao_url: Optional[str] = None

        # Step 1: Reuse cached stdportal dashboard right after login; re-fetch when user clicks Refresh
        if force_refresh or not portal_html:
            try:
                _, portal_html = live_adapter._fetch_text(home_url, method="GET")
                live_adapter._stdportal_html = portal_html
            except Exception as exc:
                errors.append(f"Không thể làm mới trang chủ stdportal: {exc}")

        if portal_html:
            thongbao_url = find_thongbao_url(portal_html, base_url=base_url)

        # Step 2: Follow the authenticated "Thông báo" page inside stdportal / thongbao.tdtu.edu.vn
        if thongbao_url:
            try:
                _, tb_html = live_adapter._fetch_text(
                    thongbao_url,
                    method="GET",
                    extra_headers={"Referer": home_url},
                )
                # Handle JSON response if the portal's Thông báo endpoint returns JSON
                stripped = tb_html.lstrip()
                if stripped.startswith("{") or stripped.startswith("["):
                    try:
                        raw_json = json.loads(tb_html)
                        records = raw_json if isinstance(raw_json, list) else (raw_json.get("data") or raw_json.get("items") or [])
                        for rec in records[:25]:
                            title = str(rec.get("title") or rec.get("tieuDe") or rec.get("TieuDe") or rec.get("name") or "").strip()
                            if not title:
                                continue
                            href = str(rec.get("url") or rec.get("link") or thongbao_url)
                            date_str = str(rec.get("date") or rec.get("ngayDang") or rec.get("NgayDang") or "")
                            low = title.lower()
                            items.append(
                                {
                                    "title": title,
                                    "date": date_str,
                                    "url": urllib.parse.urljoin(thongbao_url, href),
                                    "source": "Thông báo Cổng sinh viên TDTU",
                                    "important": any(k in low for k in ("đăng ký môn học", "đkmh", "khht", "kế hoạch học tập", "thời khóa biểu", "lịch thi", "học kỳ")),
                                }
                            )
                    except json.JSONDecodeError:
                        pass
                if not items:
                    items = parse_tdtu_news_html(tb_html, thongbao_url, "Thông báo Cổng sinh viên TDTU")
            except Exception as exc:
                errors.append(f"Không tải được mục Thông báo ({thongbao_url}): {exc}")

        # Step 3: Fallback — extract announcements directly from the authenticated stdportal dashboard HTML
        if not items and portal_html:
            items = parse_tdtu_news_html(portal_html, home_url, "Cổng thông tin sinh viên TDTU")

        return {
            "items": items[:20],
            "requires_live_login": False,
            "source_url": thongbao_url or home_url,
            "message": (
                f"Đã cập nhật {len(items)} thông báo mới nhất từ Cổng thông tin sinh viên TDTU."
                if items
                else "Đã kết nối Cổng sinh viên nhưng chưa tìm thấy danh sách thông báo dạng HTML chuẩn (có thể mục Thông báo tải bằng JS động)."
            ),
            "errors": errors,
        }
