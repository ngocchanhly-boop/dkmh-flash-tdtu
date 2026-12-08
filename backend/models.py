"""Core data models for TDTU AutoReg (Ton Duc Thang University)."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Tuple


# Official TDTU shift definitions (Ca 1 - Ca 5)
TDTU_SHIFTS: Dict[int, Dict[str, str]] = {
    1: {"label": "Ca 1", "time": "06:50 – 09:15", "periods": "Tiết 1–3", "session": "Sáng"},
    2: {"label": "Ca 2", "time": "09:25 – 11:50", "periods": "Tiết 4–6", "session": "Sáng"},
    3: {"label": "Ca 3", "time": "12:30 – 14:55", "periods": "Tiết 7–9", "session": "Chiều"},
    4: {"label": "Ca 4", "time": "15:05 – 17:30", "periods": "Tiết 10–12", "session": "Chiều"},
    5: {"label": "Ca 5", "time": "17:45 – 21:00", "periods": "Tiết 13–15", "session": "Tối"},
}

# Days of week: 2 = Thứ 2 ... 7 = Thứ 7
TDTU_DAYS: Dict[int, str] = {
    2: "Thứ 2",
    3: "Thứ 3",
    4: "Thứ 4",
    5: "Thứ 5",
    6: "Thứ 6",
    7: "Thứ 7",
}


@dataclass(frozen=True)
class TimeSlot:
    """A single scheduled meeting block (day 2..7, shift 1..5)."""

    day: int
    shift: int
    room: str
    kind: str = "LT"  # "LT" (Lý thuyết) or "TH" (Thực hành)

    @property
    def key(self) -> Tuple[int, int]:
        return (self.day, self.shift)

    def to_dict(self) -> Dict:
        shift_info = TDTU_SHIFTS.get(self.shift, {})
        return {
            "day": self.day,
            "day_label": TDTU_DAYS.get(self.day, f"Thứ {self.day}"),
            "shift": self.shift,
            "shift_label": shift_info.get("label", f"Ca {self.shift}"),
            "time": shift_info.get("time", ""),
            "room": self.room,
            "kind": self.kind,
        }


@dataclass
class Section:
    """A registrable class option (Nhóm + optional Tổ thực hành) for a course."""

    section_id: str
    course_code: str
    course_name: str
    credits: int
    group_id: str
    lab_id: Optional[str]
    lecturer: str
    capacity: int
    enrolled: int
    slots: List[TimeSlot] = field(default_factory=list)
    raw_schedule: str = ""
    waitlist_count: int = 0
    is_checked: bool = False
    is_disabled: bool = False
    can_waitlist: bool = False
    waitlist_checked: bool = False

    @property
    def remaining(self) -> int:
        return max(0, self.capacity - self.enrolled)

    @property
    def is_full(self) -> bool:
        return self.remaining <= 0

    def slot_keys(self) -> List[Tuple[int, int]]:
        return [s.key for s in self.slots]

    def to_dict(self) -> Dict:
        return {
            "section_id": self.section_id,
            "course_code": self.course_code,
            "course_name": self.course_name,
            "credits": self.credits,
            "group_id": self.group_id,
            "lab_id": self.lab_id,
            "lecturer": self.lecturer,
            "capacity": self.capacity,
            "enrolled": self.enrolled,
            "remaining": self.remaining,
            "is_full": self.is_full,
            "slots": [s.to_dict() for s in self.slots],
            "raw_schedule": self.raw_schedule,
            "waitlist_count": self.waitlist_count,
            "is_checked": self.is_checked,
            "is_disabled": self.is_disabled,
            "can_waitlist": self.can_waitlist,
            "waitlist_checked": self.waitlist_checked,
        }


@dataclass
class Course:
    """A TDTU course containing multiple registrable sections."""

    code: str
    name: str
    credits: int
    faculty: str
    has_lab: bool = False
    sections: List[Section] = field(default_factory=list)

    def to_dict(self) -> Dict:
        return {
            "code": self.code,
            "name": self.name,
            "credits": self.credits,
            "faculty": self.faculty,
            "has_lab": self.has_lab,
            "total_sections": len(self.sections),
            "open_sections": sum(1 for s in self.sections if not s.is_full),
            "sections": [s.to_dict() for s in self.sections],
        }


@dataclass
class SchedulePreferences:
    """Student time preferences and optimization strategy."""

    allowed_shifts: List[int] = field(default_factory=lambda: [1, 2, 3, 4])
    preferred_shifts: List[int] = field(default_factory=lambda: [2, 3])
    allowed_days: List[int] = field(default_factory=lambda: [2, 3, 4, 5, 6, 7])
    avoid_days: List[int] = field(default_factory=list)
    strategy: str = "compact"  # compact | balanced | no_early_morning | max_slots
    include_full_for_snipe: bool = False
    max_results: int = 3

    @classmethod
    def from_dict(cls, data: Optional[Dict]) -> "SchedulePreferences":
        if not data:
            return cls()
        allowed_shifts = [int(x) for x in data.get("allowed_shifts", [1, 2, 3, 4]) if 1 <= int(x) <= 5]
        preferred_shifts = [int(x) for x in data.get("preferred_shifts", [2, 3]) if 1 <= int(x) <= 5]
        allowed_days = [int(x) for x in data.get("allowed_days", [2, 3, 4, 5, 6, 7]) if 2 <= int(x) <= 7]
        avoid_days = [int(x) for x in data.get("avoid_days", []) if 2 <= int(x) <= 7]
        strategy = str(data.get("strategy", "compact"))
        if strategy not in ("compact", "balanced", "no_early_morning", "max_slots"):
            strategy = "compact"
        return cls(
            allowed_shifts=allowed_shifts or [1, 2, 3, 4, 5],
            preferred_shifts=preferred_shifts,
            allowed_days=allowed_days or [2, 3, 4, 5, 6, 7],
            avoid_days=avoid_days,
            strategy=strategy,
            include_full_for_snipe=bool(data.get("include_full_for_snipe", False)),
            max_results=max(1, min(10, int(data.get("max_results", 3)))),
        )


@dataclass
class SchedulePlan:
    """A conflict-free candidate schedule for selected courses."""

    rank: int
    score: float
    sections: List[Section]
    study_days: List[int]
    full_count: int
    summary: str

    def to_dict(self) -> Dict:
        return {
            "rank": self.rank,
            "score": round(self.score, 2),
            "study_days": self.study_days,
            "study_day_labels": [TDTU_DAYS.get(d, f"Thứ {d}") for d in self.study_days],
            "full_count": self.full_count,
            "summary": self.summary,
            "total_credits": sum(s.credits for s in self.sections),
            "sections": [s.to_dict() for s in self.sections],
        }


@dataclass
class StudentProfile:
    """Authenticated student information."""

    mssv: str
    full_name: str
    faculty: str
    semester: str
    mode: str  # "sandbox" | "live"

    def to_dict(self) -> Dict:
        return asdict(self)
