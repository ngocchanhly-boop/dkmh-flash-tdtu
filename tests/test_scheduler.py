"""Unit tests for Smart Scheduler Engine."""

import unittest

from backend.models import Course, SchedulePreferences, Section, TimeSlot
from backend.scheduler import find_optimal_schedules


def _make_section(
    section_id: str,
    course_code: str,
    slots: list[tuple[int, int, str]],
    capacity: int = 40,
    enrolled: int = 10,
    group_id: str = "01",
    lab_id: str | None = None,
) -> Section:
    return Section(
        section_id=section_id,
        course_code=course_code,
        course_name=f"Course {course_code}",
        credits=3,
        group_id=group_id,
        lab_id=lab_id,
        lecturer="GV Test",
        capacity=capacity,
        enrolled=enrolled,
        slots=[TimeSlot(day=d, shift=s, room="A101", kind=k) for d, s, k in slots],
    )


class TestScheduler(unittest.TestCase):
    def test_detects_theory_and_lab_conflict(self):
        # Course A has LT on Mon Ca 1 and TH on Wed Ca 2
        course_a = Course(
            code="502045",
            name="Cấu trúc dữ liệu",
            credits=4,
            faculty="CNTT",
            has_lab=True,
            sections=[
                _make_section("A-01-1", "502045", [(2, 1, "LT"), (4, 2, "TH")], lab_id="1"),
            ],
        )
        # Course B has option 1 conflicting with A's TH (Wed Ca 2), and option 2 free (Wed Ca 3)
        course_b = Course(
            code="503044",
            name="Cơ sở dữ liệu",
            credits=4,
            faculty="CNTT",
            sections=[
                _make_section("B-01", "503044", [(4, 2, "LT")], group_id="01"),
                _make_section("B-02", "503044", [(4, 3, "LT")], group_id="02"),
            ],
        )
        prefs = SchedulePreferences(allowed_shifts=[1, 2, 3, 4], allowed_days=[2, 3, 4, 5, 6])
        result = find_optimal_schedules([course_a, course_b], prefs)
        self.assertEqual(len(result["plans"]), 1)
        picked_ids = {s.section_id for s in result["plans"][0].sections}
        self.assertEqual(picked_ids, {"A-01-1", "B-02"})

    def test_avoids_existing_registered_schedule(self):
        existing = [_make_section("EXIST-01", "999999", [(2, 2, "LT")])]
        course_a = Course(
            code="502045",
            name="Mạng máy tính",
            credits=3,
            faculty="CNTT",
            sections=[
                _make_section("A-01", "502045", [(2, 2, "LT")]),  # conflicts with existing
                _make_section("A-02", "502045", [(3, 2, "LT")]),  # free
            ],
        )
        prefs = SchedulePreferences(allowed_shifts=[1, 2, 3, 4], allowed_days=[2, 3, 4, 5, 6])
        result = find_optimal_schedules([course_a], prefs, existing_registered=existing)
        self.assertEqual(len(result["plans"]), 1)
        self.assertEqual(result["plans"][0].sections[0].section_id, "A-02")

    def test_respects_shift_and_avoid_days(self):
        course = Course(
            code="503073",
            name="Lập trình Web",
            credits=3,
            faculty="CNTT",
            sections=[
                _make_section("W-01", "503073", [(2, 1, "LT")]),  # Ca 1 (not allowed)
                _make_section("W-02", "503073", [(7, 2, "LT")]),  # Saturday (avoided)
                _make_section("W-03", "503073", [(5, 3, "LT")]),  # Thu Ca 3 (valid)
            ],
        )
        prefs = SchedulePreferences(
            allowed_shifts=[2, 3],
            allowed_days=[2, 3, 4, 5, 6, 7],
            avoid_days=[7],
        )
        result = find_optimal_schedules([course], prefs)
        self.assertEqual(len(result["plans"]), 1)
        self.assertEqual(result["plans"][0].sections[0].section_id, "W-03")

    def test_compact_strategy_prefers_fewer_days(self):
        course_a = Course(
            code="A",
            name="Mon A",
            credits=3,
            faculty="CNTT",
            sections=[_make_section("A-1", "A", [(2, 2, "LT")])],
        )
        course_b = Course(
            code="B",
            name="Mon B",
            credits=3,
            faculty="CNTT",
            sections=[
                _make_section("B-same-day", "B", [(2, 3, "LT")]),
                _make_section("B-other-day", "B", [(5, 3, "LT")]),
            ],
        )
        prefs = SchedulePreferences(
            allowed_shifts=[2, 3],
            preferred_shifts=[2, 3],
            strategy="compact",
        )
        result = find_optimal_schedules([course_a, course_b], prefs)
        self.assertGreaterEqual(len(result["plans"]), 2)
        best_ids = {s.section_id for s in result["plans"][0].sections}
        self.assertIn("B-same-day", best_ids)

    def test_full_section_excluded_unless_snipe_enabled(self):
        course = Course(
            code="504001",
            name="Trí tuệ nhân tạo",
            credits=3,
            faculty="CNTT",
            sections=[_make_section("AI-01", "504001", [(3, 2, "LT")], capacity=40, enrolled=40)],
        )
        prefs_no_snipe = SchedulePreferences(include_full_for_snipe=False)
        res1 = find_optimal_schedules([course], prefs_no_snipe)
        self.assertEqual(len(res1["plans"]), 0)
        self.assertTrue(len(res1["warnings"]) > 0)

        prefs_snipe = SchedulePreferences(include_full_for_snipe=True)
        res2 = find_optimal_schedules([course], prefs_snipe)
        self.assertEqual(len(res2["plans"]), 1)
        self.assertEqual(res2["plans"][0].full_count, 1)

    def test_impossible_schedule_returns_clear_warning(self):
        # Two courses that only exist at the exact same slot
        c1 = Course("C1", "Môn 1", 3, "CNTT", sections=[_make_section("C1-1", "C1", [(2, 2, "LT")])])
        c2 = Course("C2", "Môn 2", 3, "CNTT", sections=[_make_section("C2-1", "C2", [(2, 2, "LT")])])
        result = find_optimal_schedules([c1, c2], SchedulePreferences())
        self.assertEqual(result["plans"], [])
        self.assertTrue(any("không trùng ca" in w.lower() for w in result["warnings"]))


if __name__ == "__main__":
    unittest.main()
