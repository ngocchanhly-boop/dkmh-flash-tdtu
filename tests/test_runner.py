"""Unit tests for AutoRegRunner (registration, fallback, auto-sniper, stop)."""

import time
import unittest

from backend.adapters.tdtu_sandbox import TDTUSandboxAdapter
from backend.models import SchedulePreferences
from backend.runner import AutoRegRunner


class TestAutoRegRunner(unittest.TestCase):
    def _wait_done(self, runner: AutoRegRunner, timeout: float = 3.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            state = runner.get_state()
            if state["status"] in ("completed", "stopped"):
                return state
            time.sleep(0.03)
        return runner.get_state()

    def test_direct_registration_succeeds(self):
        adapter = TDTUSandboxAdapter()
        adapter.login("52200123")
        runner = AutoRegRunner()
        prefs = SchedulePreferences(allowed_shifts=[1, 2, 3, 4])

        runner.start(adapter, ["504008-N02", "502051-N01"], prefs, auto_snipe=False)
        state = self._wait_done(runner)

        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["results"]["504008-N02"]["status"], "registered")
        self.assertEqual(state["results"]["502051-N01"]["status"], "registered")
        registered_ids = {s.section_id for s in adapter.get_registered()}
        self.assertEqual(registered_ids, {"504008-N02", "502051-N01"})

    def test_full_section_triggers_automatic_fallback(self):
        adapter = TDTUSandboxAdapter()
        adapter.login("52200123")
        runner = AutoRegRunner()
        # 504045-N01 is full (45/45), while 504045-N02 and N03 are open
        prefs = SchedulePreferences(allowed_shifts=[1, 2, 3, 4], allowed_days=[2, 3, 4, 5, 6])

        runner.start(adapter, ["504045-N01"], prefs, auto_snipe=False)
        state = self._wait_done(runner)

        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["results"]["504045-N01"]["status"], "registered")
        self.assertIn("actual_section_id", state["results"]["504045-N01"])
        self.assertEqual(len(adapter.get_registered()), 1)

    def test_auto_sniper_catches_seat_when_dropped(self):
        adapter = TDTUSandboxAdapter()
        adapter.login("52200123")
        runner = AutoRegRunner()
        # Restrict strictly to Tuesday Ca 2 so ONLY the full section 504045-N01 matches (no fallback)
        prefs = SchedulePreferences(allowed_shifts=[2], allowed_days=[3], include_full_for_snipe=True)

        runner.start(adapter, ["504045-N01"], prefs, auto_snipe=True, retry_interval=0.05, max_snipe_rounds=30)
        time.sleep(0.12)
        self.assertEqual(runner.get_state()["status"], "sniping")

        # Simulate another student dropping the class
        freed = adapter.simulate_seat_drop("504045-N01")
        self.assertEqual(len(freed), 1)

        state = self._wait_done(runner, timeout=2.0)
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["results"]["504045-N01"]["status"], "registered")
        self.assertEqual([s.section_id for s in adapter.get_registered()], ["504045-N01"])

    def test_stop_halts_sniping_cleanly(self):
        adapter = TDTUSandboxAdapter()
        adapter.login("52200123")
        runner = AutoRegRunner()
        prefs = SchedulePreferences(allowed_shifts=[2], allowed_days=[3], include_full_for_snipe=True)

        runner.start(adapter, ["504045-N01"], prefs, auto_snipe=True, retry_interval=0.1, max_snipe_rounds=50)
        time.sleep(0.12)
        runner.stop()
        state = self._wait_done(runner, timeout=1.0)
        self.assertEqual(state["status"], "stopped")

    def test_auto_logout_skipped_when_registration_fails(self):
        adapter = TDTUSandboxAdapter()
        adapter.login("52200123")
        runner = AutoRegRunner()
        prefs = SchedulePreferences(allowed_shifts=[2], allowed_days=[3])
        # 504045-N01 is full and auto_snipe=False with no fallback -> fails
        runner.start(
            adapter,
            ["504045-N01"],
            prefs,
            auto_snipe=False,
            auto_logout_on_complete=True,
        )
        state = self._wait_done(runner, timeout=1.0)
        self.assertEqual(state["status"], "completed")
        # User must stay logged in so they can retry!
        self.assertIsNotNone(adapter.get_profile())

    def test_runner_pauses_for_captcha_verification_and_resumes(self):
        from backend.adapters.base import RegistrationResult

        adapter = TDTUSandboxAdapter()
        adapter.login("52200123")
        orig_register = adapter.register_section

        def guarded_register(section_id: str, verification=None):
            if not verification or verification.get("captcha_text") != "AB12":
                return RegistrationResult(
                    False,
                    "VERIFICATION_REQUIRED",
                    "Nhập mã CAPTCHA",
                    challenge={"section_id": section_id, "needs_captcha": True, "needs_password": False},
                )
            return orig_register(section_id)

        adapter.register_section = guarded_register  # type: ignore[method-assign]

        runner = AutoRegRunner()
        runner.start(adapter, ["504008-N02"], SchedulePreferences(), auto_snipe=False)
        # Wait until runner enters waiting_verification
        for _ in range(40):
            if runner.get_state()["status"] == "waiting_verification":
                break
            time.sleep(0.03)
        self.assertEqual(runner.get_state()["status"], "waiting_verification")

        # User submits CAPTCHA text -> runner resumes and registers!
        runner.submit_verification(captcha_text="AB12")
        state = self._wait_done(runner, timeout=2.0)
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["results"]["504008-N02"]["status"], "registered")

    def test_auto_watch_optimizes_and_registers(self):
        adapter = TDTUSandboxAdapter()
        adapter.login("52200123")
        runner = AutoRegRunner()
        prefs = SchedulePreferences(allowed_shifts=[2, 3, 4], allowed_days=[2, 3, 4, 5, 6])

        runner.start_watch(
            adapter,
            ["602021", "603062"],
            prefs,
            auto_snipe=False,
            poll_interval=0.05,
            auto_logout_on_complete=False,
        )
        state = self._wait_done(runner, timeout=2.0)
        self.assertEqual(state["status"], "completed")
        reg_codes = {s.course_code for s in adapter.get_registered()}
        self.assertEqual(reg_codes, {"602021", "603062"})

    def test_sandbox_captcha_lab_challenge_and_verify(self):
        adapter = TDTUSandboxAdapter()
        adapter.login("52200123")
        adapter.set_captcha_enabled(True)

        # First attempt returns VERIFICATION_REQUIRED with synthetic SVG CAPTCHA image
        res1 = adapter.register_section("504008-N02")
        self.assertFalse(res1.success)
        self.assertEqual(res1.code, "VERIFICATION_REQUIRED")
        self.assertTrue(res1.challenge["captcha_image"].startswith("data:image/svg+xml;base64,"))

        # Grab generated answer from store and verify one-use registration succeeds
        correct_ans = adapter._captcha_store._store["504008-N02"]["answer"]
        res2 = adapter.register_section("504008-N02", verification={"captcha_text": correct_ans})
        self.assertTrue(res2.success)
        self.assertEqual([s.section_id for s in adapter.get_registered()], ["504008-N02"])


if __name__ == "__main__":
    unittest.main()
