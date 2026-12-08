"""Integration tests for local REST API endpoints."""

import json
import threading
import time
import unittest
import urllib.request

from backend.api import AppState, create_server


class TestAPI(unittest.TestCase):
    def setUp(self):
        self.state = AppState()
        self.server = create_server(host="127.0.0.1", port=0, state=self.state)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _get(self, path: str) -> dict:
        with urllib.request.urlopen(self.base_url + path, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _post(self, path: str, payload: dict) -> dict:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def test_full_sandbox_login_optimize_and_autoreg_flow(self):
        # 1. Status starts unauthenticated in sandbox mode
        st = self._get("/api/status")
        self.assertEqual(st["mode"], "sandbox")
        self.assertFalse(st["authenticated"])

        # 2. Login
        login = self._post("/api/login", {"mode": "sandbox", "mssv": "52200888"})
        self.assertEqual(login["profile"]["mssv"], "52200888")

        # 3. Fetch courses
        courses = self._get("/api/courses")["courses"]
        self.assertGreaterEqual(len(courses), 10)

        # 4. Optimize schedule for 3 courses avoiding Saturday and Ca 1
        opt = self._post(
            "/api/schedule/optimize",
            {
                "course_codes": ["502045", "503044", "504008"],
                "preferences": {
                    "allowed_shifts": [2, 3, 4],
                    "preferred_shifts": [2, 3],
                    "allowed_days": [2, 3, 4, 5, 6],
                    "avoid_days": [7],
                    "strategy": "compact",
                },
            },
        )
        self.assertGreaterEqual(len(opt["plans"]), 1)
        best_plan = opt["plans"][0]
        section_ids = [s["section_id"] for s in best_plan["sections"]]
        self.assertEqual(len(section_ids), 3)

        # 5. Start auto-registration
        self._post(
            "/api/autoreg/start",
            {
                "section_ids": section_ids,
                "auto_snipe": False,
                "auto_logout_on_complete": False,
                "preferences": {"allowed_shifts": [2, 3, 4], "allowed_days": [2, 3, 4, 5, 6]},
            },
        )
        # Wait briefly for background thread
        for _ in range(40):
            rstate = self._get("/api/autoreg/state")
            if rstate["status"] == "completed":
                break
            time.sleep(0.05)

        reg = self._get("/api/registered")
        self.assertEqual(len(reg["registered"]), 3)
        self.assertGreater(reg["total_credits"], 0)

        # 6. Drop one course and verify count drops to 2
        dropped_id = reg["registered"][0]["section_id"]
        drop_res = self._post("/api/drop", {"section_id": dropped_id})
        self.assertTrue(drop_res["success"])
        self.assertEqual(len(self._get("/api/registered")["registered"]), 2)

    def test_multi_user_session_isolation_and_auto_logout(self):
        import http.cookiejar

        # Spin up a multi-user server (fixed_state=None)
        server = create_server(host="127.0.0.1", port=0)
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()

        try:
            opener_a = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            opener_b = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

            def req(opener, path, payload=None):
                data = json.dumps(payload).encode("utf-8") if payload is not None else None
                headers = {"Content-Type": "application/json"} if payload is not None else {}
                r = urllib.request.Request(base + path, data=data, headers=headers, method="POST" if payload is not None else "GET")
                with opener.open(r, timeout=5) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            # User A and User B log in simultaneously
            req(opener_a, "/api/login", {"mode": "sandbox", "mssv": "52200001"})
            req(opener_b, "/api/login", {"mode": "sandbox", "mssv": "52200002"})

            st_a = req(opener_a, "/api/status")
            st_b = req(opener_b, "/api/status")
            self.assertEqual(st_a["profile"]["mssv"], "52200001")
            self.assertEqual(st_b["profile"]["mssv"], "52200002")

            # User A runs auto-reg with auto_logout_on_complete=True
            req(
                opener_a,
                "/api/autoreg/start",
                {
                    "section_ids": ["504008-N02"],
                    "auto_snipe": False,
                    "auto_logout_on_complete": True,
                },
            )
            for _ in range(40):
                if not req(opener_a, "/api/status")["authenticated"]:
                    break
                time.sleep(0.05)

            # User A is now automatically logged out, while User B remains logged in untouched
            self.assertFalse(req(opener_a, "/api/status")["authenticated"])
            self.assertTrue(req(opener_b, "/api/status")["authenticated"])
            self.assertEqual(req(opener_b, "/api/status")["profile"]["mssv"], "52200002")

            # User A logs back in and still sees their registered course intact
            req(opener_a, "/api/login", {"mode": "sandbox", "mssv": "52200001"})
            reg_a = req(opener_a, "/api/registered")["registered"]
            self.assertEqual([s["section_id"] for s in reg_a], ["504008-N02"])
            self.assertEqual(len(req(opener_b, "/api/registered")["registered"]), 0)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
