"""Smart Scheduler Engine for TDTU AutoReg.

Finds conflict-free, preference-optimized combinations of TDTU sections
(including both theory and lab/practice slots) using pruned backtracking.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Set, Tuple

from backend.models import Course, SchedulePlan, SchedulePreferences, Section


def has_conflict(section: Section, occupied: Set[Tuple[int, int]]) -> bool:
    """Return True if any (day, shift) slot of section overlaps occupied slots."""
    for key in section.slot_keys():
        if key in occupied:
            return True
    return False


def section_matches_preferences(section: Section, prefs: SchedulePreferences) -> bool:
    """Return True if every slot in the section obeys allowed days, allowed shifts, and availability."""
    if not prefs.include_full_for_snipe and section.is_full:
        return False
    allowed_shifts = set(prefs.allowed_shifts)
    allowed_days = set(prefs.allowed_days) - set(prefs.avoid_days)
    for slot in section.slots:
        if slot.shift not in allowed_shifts:
            return False
        if slot.day not in allowed_days:
            return False
    return True


def score_plan(sections: List[Section], prefs: SchedulePreferences) -> Tuple[float, List[int], int]:
    """Compute a preference score for a conflict-free combination of sections.

    Higher score is better. Returns (score, sorted_study_days, full_count).
    """
    score = 100.0
    days: Set[int] = set()
    preferred_shifts = set(prefs.preferred_shifts)
    full_count = 0

    for sec in sections:
        if sec.is_full:
            full_count += 1
            score -= 25.0
        else:
            # Reward availability slightly in all modes, strongly in max_slots
            slot_ratio = sec.remaining / max(1, sec.capacity)
            weight = 35.0 if prefs.strategy == "max_slots" else 8.0
            score += slot_ratio * weight

        for slot in sec.slots:
            days.add(slot.day)
            if slot.shift in preferred_shifts:
                score += 12.0
            if prefs.strategy == "no_early_morning" and slot.shift == 1:
                score -= 22.0
            if slot.day == 7:  # Slight preference to keep Saturday free if possible
                score -= 5.0

    sorted_days = sorted(days)
    num_days = len(sorted_days)

    if prefs.strategy == "compact":
        # Strongly reward fewer distinct study days
        score += (6 - num_days) * 14.0
    elif prefs.strategy == "balanced":
        # Penalize packing > 3 shifts into a single day
        day_counts: Dict[int, int] = {}
        for sec in sections:
            for slot in sec.slots:
                day_counts[slot.day] = day_counts.get(slot.day, 0) + 1
        max_per_day = max(day_counts.values()) if day_counts else 0
        if max_per_day <= 2:
            score += 18.0
        elif max_per_day >= 4:
            score -= 15.0

    return score, sorted_days, full_count


def _build_summary(study_days: List[int], full_count: int, prefs: SchedulePreferences) -> str:
    parts = [f"{len(study_days)} ngày/tuần"]
    if 7 not in study_days:
        parts.append("Nghỉ Thứ 7")
    if full_count == 0:
        parts.append("Tất cả còn chỗ")
    else:
        parts.append(f"{full_count} lớp đang đầy (sẽ săn chỗ)")
    strategy_names = {
        "compact": "Học dồn",
        "balanced": "Cân bằng",
        "no_early_morning": "Tránh Ca 1",
        "max_slots": "Ưu tiên nhiều chỗ",
    }
    parts.append(strategy_names.get(prefs.strategy, prefs.strategy))
    return " • ".join(parts)


def find_optimal_schedules(
    courses: List[Course],
    prefs: SchedulePreferences,
    existing_registered: Optional[List[Section]] = None,
    max_nodes: int = 15000,
) -> Dict:
    """Find top-K conflict-free schedules matching student preferences.

    Returns a dict with:
      - plans: List[SchedulePlan]
      - warnings: List[str] (explaining why no plan or partial constraints occurred)
    """
    if not courses:
        return {"plans": [], "warnings": ["Chưa chọn môn học nào."]}

    base_occupied: Set[Tuple[int, int]] = set()
    already_registered_codes: Set[str] = set()
    for reg in existing_registered or []:
        already_registered_codes.add(reg.course_code)
        for key in reg.slot_keys():
            base_occupied.add(key)

    warnings: List[str] = []
    target_courses: List[Course] = []
    for c in courses:
        if c.code in already_registered_codes:
            warnings.append(f"Môn {c.code} ({c.name}) đã được đăng ký trước đó, tự động bỏ qua.")
            continue
        target_courses.append(c)

    if not target_courses:
        return {"plans": [], "warnings": warnings or ["Tất cả môn đã chọn đều đã được đăng ký."]}

    # Filter candidate sections per course
    candidates_per_course: List[Tuple[Course, List[Section]]] = []
    for course in target_courses:
        valid = [
            sec
            for sec in course.sections
            if section_matches_preferences(sec, prefs) and not has_conflict(sec, base_occupied)
        ]
        if not valid:
            reason = (
                f"Môn {course.code} ({course.name}) không có nhóm lớp nào khớp điều kiện Ca/Thứ"
                + (" hoặc đã trùng lịch đã đăng ký." if prefs.include_full_for_snipe else ", còn chỗ trống, hoặc không trùng lịch đã đăng ký.")
            )
            warnings.append(reason)
            return {"plans": [], "warnings": warnings}

        # Sort sections heuristically so best options are explored first
        valid.sort(
            key=lambda s: (
                s.is_full,
                -sum(1 for sl in s.slots if sl.shift in prefs.preferred_shifts),
                -s.remaining,
            )
        )
        candidates_per_course.append((course, valid))

    # Order courses by fewest candidates first (MRV heuristic) for fast pruning
    candidates_per_course.sort(key=lambda item: len(item[1]))

    found: List[Tuple[float, List[Section], List[int], int]] = []
    nodes_visited = 0

    def backtrack(idx: int, current: List[Section], occupied: Set[Tuple[int, int]]) -> None:
        nonlocal nodes_visited
        if nodes_visited >= max_nodes:
            return
        nodes_visited += 1

        if idx == len(candidates_per_course):
            sc, study_days, full_count = score_plan(current, prefs)
            found.append((sc, list(current), study_days, full_count))
            return

        _, sections = candidates_per_course[idx]
        for sec in sections:
            if has_conflict(sec, occupied):
                continue
            keys = sec.slot_keys()
            # Ensure section itself doesn't have duplicate slots
            if len(keys) != len(set(keys)):
                continue
            for k in keys:
                occupied.add(k)
            current.append(sec)
            backtrack(idx + 1, current, occupied)
            current.pop()
            for k in keys:
                occupied.remove(k)
            if nodes_visited >= max_nodes:
                break

    backtrack(0, [], set(base_occupied))

    if not found:
        warnings.append(
            "Không tìm thấy tổ hợp lịch học không trùng ca cho tất cả các môn đã chọn. "
            "Hãy thử mở rộng thêm Ca học, Thứ học, hoặc bật tùy chọn 'Bao gồm lớp đang đầy để săn chỗ'."
        )
        return {"plans": [], "warnings": warnings}

    # Sort descending by score and deduplicate by set of section_ids
    found.sort(key=lambda item: item[0], reverse=True)
    plans: List[SchedulePlan] = []
    seen_keys: Set[Tuple[str, ...]] = set()
    for sc, secs, study_days, full_count in found:
        sig = tuple(sorted(s.section_id for s in secs))
        if sig in seen_keys:
            continue
        seen_keys.add(sig)
        # Keep deterministic display order by course_code
        ordered_secs = sorted(secs, key=lambda s: s.course_code)
        plans.append(
            SchedulePlan(
                rank=len(plans) + 1,
                score=sc,
                sections=ordered_secs,
                study_days=study_days,
                full_count=full_count,
                summary=_build_summary(study_days, full_count, prefs),
            )
        )
        if len(plans) >= prefs.max_results:
            break

    return {"plans": plans, "warnings": warnings}
