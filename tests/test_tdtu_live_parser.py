"""Unit tests for TDTU Live ASP.NET WebForms HTML parser (dkmh.tdtu.edu.vn/default.aspx)."""

import unittest

from backend.adapters.tdtu_live import (
    detect_captcha_challenge,
    find_dkmh_sso_link,
    find_thongbao_url,
    parse_stdportal_login_token,
    parse_tdtu_dky_page_html,
    parse_tdtu_enrolled_html,
    parse_tdtu_news_html,
    parse_tdtu_period_mask,
    parse_tdtu_portal_html,
    parse_tdtu_schedule_cell,
    parse_tdtu_study_plan_html,
)


SAMPLE_OUTSIDE_WINDOW_HTML = """
<html>
<body>
  <form method="post" action="default.aspx?go=home">
    <input type="hidden" name="__VIEWSTATE" value="abcVIEWSTATE123" />
    <input type="hidden" name="__VIEWSTATEGENERATOR" value="CA0B0334" />
    <div class="sem">HK2/2026-2027</div>
    <div class="nav">
      <a href="default.aspx?go=home">Trang chủ | Home page</a>
      <a href="default.aspx?go=kqkhht">KQ đăng ký KHHT | Study plan registration result</a>
      <a href="default.aspx?go=kqdk">Môn học đã đăng ký | Enrolled courses</a>
      <a href="default.aspx?go=tkb">Xem TKB học | See the study schedule</a>
      <span>Chào Nguyễn Văn A</span>
    </div>
    <div class="sidebar">
      <div>Sinh viên | Student</div>
      <div>Nguyễn Văn A</div>
      <div>(52200123)</div>
      <div>Lớp | Class: 26H60301</div>
      <div>Ngành | Major: Công nghệ thông tin</div>
    </div>
    <div class="announcement">Đăng nhập thành công | Logged in successfully</div>
  </form>
</body>
</html>
"""

SAMPLE_OPEN_WINDOW_HTML = SAMPLE_OUTSIDE_WINDOW_HTML.replace(
    '<a href="default.aspx?go=kqdk">Môn học đã đăng ký | Enrolled courses</a>',
    '<a href="default.aspx?go=dkmh">Đăng ký môn học | Course registration</a>\n'
    '<a href="default.aspx?go=kqdk">Môn học đã đăng ký | Enrolled courses</a>',
)


class TestTDTULiveParser(unittest.TestCase):
    def test_parses_student_profile_and_detects_closed_window(self):
        meta = parse_tdtu_portal_html(SAMPLE_OUTSIDE_WINDOW_HTML)
        self.assertTrue(meta["logged_in_banner"])
        self.assertEqual(meta["mssv"], "52200123")
        self.assertEqual(meta["full_name"], "Nguyễn Văn A")
        self.assertEqual(meta["semester"], "HK2/2026-2027")
        self.assertEqual(meta["faculty"], "Công nghệ thông tin")
        self.assertFalse(meta["registration_open"])
        self.assertEqual(meta["menus"]["enrolled"], "default.aspx?go=kqdk")
        self.assertEqual(meta["menus"]["timetable"], "default.aspx?go=tkb")
        self.assertEqual(meta["aspnet_state"]["__VIEWSTATE"], "abcVIEWSTATE123")

    def test_detects_open_registration_window(self):
        meta = parse_tdtu_portal_html(SAMPLE_OPEN_WINDOW_HTML)
        self.assertTrue(meta["registration_open"])
        self.assertEqual(meta["menus"]["register"], "default.aspx?go=dkmh")

    def test_parses_study_plan_table(self):
        html = """
        <table>
          <tr><th>STT</th><th>Mã MH</th><th>Tên môn học</th><th>TC</th><th>Cho phép</th><th>Lý do</th><th>Ngày đăng ký</th></tr>
          <tr><td>1</td><td>306102</td><td>Triết học Mác - Lênin</td><td>3</td><td><img src="check_ok.png"/></td><td></td><td>28/10/2026 15:41:31</td></tr>
          <tr><td>2</td><td>602021</td><td>Hóa đại cương B</td><td>2</td><td><img src="check_ok.png"/></td><td></td><td>28/10/2026 16:03:03</td></tr>
          <tr><td>7</td><td>C01145</td><td>Thống kê trong khoa học sự sống</td><td>2</td><td><img src="check_ok.png"/></td><td></td><td>28/10/2026 16:03:03</td></tr>
        </table>
        """
        items = parse_tdtu_study_plan_html(html)
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0]["code"], "306102")
        self.assertEqual(items[0]["credits"], 3)
        self.assertTrue(items[0]["allowed"])
        self.assertEqual(items[2]["code"], "C01145")

    def test_extracts_stdportal_token_and_dkmh_sso_link(self):
        login_html = '<form><input name="__RequestVerificationToken" type="hidden" value="TOK123XYZ" /></form>'
        self.assertEqual(parse_stdportal_login_token(login_html), "TOK123XYZ")

        dashboard_html = (
            '<div class="tiles">'
            '<a href="https://dkmh.tdtu.edu.vn/default.aspx?go=home&amp;Token=abc123&amp;RequestId=999">Đăng ký môn học</a>'
            '</div>'
        )
        sso_link = find_dkmh_sso_link(dashboard_html)
        self.assertEqual(
            sso_link,
            "https://dkmh.tdtu.edu.vn/default.aspx?go=home&Token=abc123&RequestId=999",
        )

    def test_news_parser_prioritizes_registration_announcements(self):
        html = """
        <div>
          <a href="/tin-tuc/hoat-dong-the-thao-sinh-vien-tdtu">Hoạt động giao lưu thể thao sinh viên toàn trường</a>
          <a href="/hoc-vu/thong-bao-dang-ky-mon-hoc-hk2-2026-2027">Thông báo lịch Đăng ký môn học HK2/2026-2027 chính thức</a>
        </div>
        """
        items = parse_tdtu_news_html(html, "https://undergrad.tdtu.edu.vn", "Phòng Đại học TDTU")
        self.assertEqual(len(items), 2)
        self.assertTrue(items[0]["important"])
        self.assertIn("Đăng ký môn học", items[0]["title"])

    def test_finds_thongbao_url_inside_stdportal(self):
        html = '<nav><a href="https://thongbao.tdtu.edu.vn/default.aspx?Token=xyz">Thông báo</a></nav>'
        url = find_thongbao_url(html)
        self.assertEqual(url, "https://thongbao.tdtu.edu.vn/default.aspx?Token=xyz")

    def test_parses_enrolled_courses_html(self):
        html = """
        <table>
          <tr><th>STT</th><th>Mã MH</th><th>Tên môn học</th><th>Nhóm</th><th>TC</th></tr>
          <tr><td>1</td><td>306102</td><td>Triết học Mác - Lênin</td><td>02</td><td>3</td></tr>
          <tr><td>2</td><td>603146</td><td>Hóa sinh</td><td>01</td><td>3</td></tr>
        </table>
        """
        secs = parse_tdtu_enrolled_html(html)
        self.assertEqual(len(secs), 2)
        self.assertEqual(secs[0].course_code, "306102")
        self.assertEqual(secs[0].group_id, "02")
        self.assertEqual(secs[1].course_code, "603146")

    def test_decodes_all_five_tdtu_period_masks(self):
        self.assertEqual(parse_tdtu_period_mask("123-------------"), [1])
        self.assertEqual(parse_tdtu_period_mask("---456----------"), [2])
        self.assertEqual(parse_tdtu_period_mask("------789-------"), [3])
        self.assertEqual(parse_tdtu_period_mask("---------012----"), [4])
        self.assertEqual(parse_tdtu_period_mask("------------345-"), [5])

        slots = parse_tdtu_schedule_cell("---------012----, Thứ 4, Phòng C402, --234--7890-\n123-------------, Thứ 2, Phòng A101, --234-")
        self.assertEqual([(s.day, s.shift, s.room) for s in slots], [(4, 4, "C402"), (2, 1, "A101")])

    def test_parses_real_tdtu_dky_page_html(self):
        html = """
        <form method="post" action="default.aspx?go=dky">
          <input type="hidden" name="__VIEWSTATE" value="VS_REAL_123" />
          <input type="hidden" name="__EVENTVALIDATION" value="EV_REAL_456" />
          <input type="submit" name="ctl00$btnDangKy" value="Đăng ký" />
          <input type="submit" name="ctl00$btnHuy" value="Hủy các môn đã đăng ký" />
          <table>
            <tr><th>Chọn</th><th>Mã MH</th><th>Môn học</th><th>Số TC</th><th>Nhóm</th><th>SL/Tối đa</th><th>Lịch học</th><th>Tên giảng viên</th></tr>
            <tr>
              <td><input type="checkbox" name="chk_001123_01" value="1001" /></td>
              <td>001123</td><td>Nghe 4</td><td>3</td><td>01</td><td>44/48</td>
              <td>---------012----, Thứ 4, Phòng C301, --234--7890-</td><td>Ms. Lan</td>
            </tr>
            <tr>
              <td><input type="checkbox" name="chk_D01101_01" value="2001" checked="checked" /></td>
              <td>D01101</td><td>GDTC 1 - Bóng đá</td><td>0</td><td>01</td><td>58/60</td>
              <td>123-------------, Thứ 2, Phòng Sân B, ---34--7890-</td><td>ThS. Hùng</td>
            </tr>
            <tr>
              <td><input type="checkbox" name="chk_D01101_04" value="2004" /></td>
              <td>D01101</td><td>GDTC 1 - Bóng đá</td><td>0</td><td>04</td><td>60/60</td>
              <td>123-------------, Thứ 4, Phòng Sân B, --234--7890-</td><td>ThS. Hùng</td>
            </tr>
          </table>
        </form>
        """
        parsed = parse_tdtu_dky_page_html(html)
        self.assertEqual(len(parsed["courses"]), 2)
        self.assertEqual(parsed["hidden_inputs"]["__VIEWSTATE"], "VS_REAL_123")
        self.assertEqual(parsed["register_btn"], ("ctl00$btnDangKy", "Đăng ký"))
        self.assertEqual(parsed["drop_btn"], ("ctl00$btnHuy", "Hủy các môn đã đăng ký"))
        self.assertEqual(parsed["checked_section_ids"], ["D01101-N01"])
        self.assertIn("001123-N01", parsed["checkbox_map"])

        # Verify parsed slots and capacity/full status
        nghe4 = [c for c in parsed["courses"] if c.code == "001123"][0]
        self.assertEqual(nghe4.sections[0].remaining, 4)
        self.assertEqual([(s.day, s.shift) for s in nghe4.sections[0].slots], [(4, 4)])

        gdtc = [c for c in parsed["courses"] if c.code == "D01101"][0]
        full_sec = [s for s in gdtc.sections if s.group_id == "04"][0]
        self.assertTrue(full_sec.is_full)

    def test_detects_captcha_and_password_confirm_on_dky_page(self):
        html = """
        <form method="post" action="default.aspx?go=dky">
          <img id="imgCaptcha" src="/CaptchaImage.ashx?t=123" alt="Captcha" />
          <input type="text" name="ctl00$txtCaptcha" id="txtCaptcha" />
          <input type="password" name="ctl00$txtConfirmPass" id="txtConfirmPass" />
          <input type="submit" name="ctl00$btnDangKy" value="Đăng ký" />
        </form>
        """
        parsed = parse_tdtu_dky_page_html(html)
        self.assertEqual(parsed["captcha_field"], "ctl00$txtCaptcha")
        self.assertEqual(parsed["captcha_img_src"], "/CaptchaImage.ashx?t=123")
        self.assertEqual(parsed["password_confirm_field"], "ctl00$txtConfirmPass")

    def test_auto_fills_password_confirm_from_ram_and_wipes_on_logout(self):
        from backend.adapters.tdtu_live import TDTULiveAdapter
        from backend.models import StudentProfile

        adapter = TDTULiveAdapter()
        adapter._profile = StudentProfile("52200123", "Test", "CNTT", "HK2", "live")
        adapter._session_password = "MySecretSessionPass"

        before_html = """
        <form method="post" action="default.aspx?go=dky">
          <input type="hidden" name="__VIEWSTATE" value="VS1" />
          <input type="password" name="ctl00$txtConfirmPass" />
          <input type="submit" name="ctl00$btnDangKy" value="Đăng ký" />
          <table>
            <tr><td><input type="checkbox" name="chk_001123_01" value="1" /></td>
                <td>001123</td><td>Nghe 4</td><td>3</td><td>01</td><td>10/40</td>
                <td>123-------------, Thứ 2, Phòng A101, --234-</td><td>GV</td></tr>
          </table>
        </form>
        """
        after_html = before_html.replace(
            'name="chk_001123_01" value="1" />',
            'name="chk_001123_01" value="1" checked="checked" />',
        )
        posted_forms = []

        def fake_fetch(url, method="GET", form_data=None, extra_headers=None):
            if method == "POST":
                posted_forms.append(dict(form_data or {}))
                return 200, after_html
            return 200, before_html

        adapter._fetch_text = fake_fetch  # type: ignore[method-assign]
        res = adapter.register_section("001123-N01")
        self.assertTrue(res.success)
        self.assertEqual(posted_forms[0]["ctl00$txtConfirmPass"], "MySecretSessionPass")

        # Logout wipes password from RAM immediately
        adapter.logout()
        self.assertEqual(adapter._session_password, "")

    def test_detects_all_common_captcha_types(self):
        r1 = detect_captcha_challenge("https://example.com", '<div class="g-recaptcha"></div>')
        self.assertTrue(r1["detected"])
        self.assertIn("Google reCAPTCHA", r1["types"])

        r2 = detect_captcha_challenge("https://example.com", '<div class="cf-turnstile"></div>')
        self.assertTrue(r2["detected"])
        self.assertIn("Cloudflare Turnstile", r2["types"])

        r3 = detect_captcha_challenge("https://dkmh.tdtu.edu.vn/default.aspx?go=dky", "<p>Nhập mã bảo mật</p>")
        self.assertTrue(r3["detected"])

        r_clean = detect_captcha_challenge("https://dkmh.tdtu.edu.vn/default.aspx?go=dky", "<table><tr><td>001123</td></tr></table>")
        self.assertFalse(r_clean["detected"])

    def test_parses_real_8col_tdtu_dky_screenshot_layout(self):
        html = """
        <form method="post" action="default.aspx?go=dky">
          <input type="hidden" name="__VIEWSTATE" value="VS8COL" />
          <input type="submit" name="ctl00$btnDangKy" value="Đăng ký" />
          <table>
            <tr>
              <td><input type="checkbox" name="chk_L00049_01" value="1" /></td>
              <td><input type="checkbox" name="wl_L00049_01" value="1" /></td>
              <td>L00049</td>
              <td>Những kỹ năng thiết yếu cho sự phát triển bền vững - Kỹ năng chuyển hóa cảm xúc</td>
              <td>01</td>
              <td><span>128/125</span></td>
              <td>0</td>
              <td>-23456---------, Thứ 2, Phòng , -23--------67------</td>
            </tr>
            <tr>
              <td><input type="checkbox" name="chk_000000_07" value="1" checked="checked" disabled="disabled" /></td>
              <td><input type="checkbox" name="wl_000000_07" value="1" /></td>
              <td>000000</td>
              <td>Lịch học Tiếng Anh dự kiến</td>
              <td>07</td>
              <td><span>591/400</span></td>
              <td>0</td>
              <td>------789------, Thứ 2, Phòng , 12345---90-23------</td>
            </tr>
            <tr>
              <td><input type="checkbox" name="chk_KHSH01_37" value="1" checked="checked" /></td>
              <td><input type="checkbox" name="wl_KHSH01_37" value="1" /></td>
              <td>KHSH01</td>
              <td>Sinh hoạt chủ đề khoa KHUD</td>
              <td>37</td>
              <td><span>26/24</span></td>
              <td>0</td>
              <td>---------012---, Thứ 6, Phòng , 1-345--------------</td>
            </tr>
          </table>
        </form>
        """
        parsed = parse_tdtu_dky_page_html(html)
        by_code = {c.code: c for c in parsed["courses"]}
        self.assertIn("L00049", by_code)
        sec1 = by_code["L00049"].sections[0]
        self.assertEqual(sec1.group_id, "01")
        self.assertEqual(sec1.enrolled, 128)
        self.assertEqual(sec1.capacity, 125)
        self.assertTrue(sec1.is_full)
        self.assertEqual(sec1.waitlist_count, 0)
        self.assertFalse(sec1.is_checked)
        self.assertFalse(sec1.is_disabled)
        self.assertTrue(sec1.can_waitlist)
        self.assertIn("-23456---------", sec1.raw_schedule)
        self.assertEqual([(s.day, s.shift) for s in sec1.slots], [(2, 1), (2, 2)])

        sec2 = by_code["000000"].sections[0]
        self.assertEqual(sec2.group_id, "07")
        self.assertEqual(sec2.enrolled, 591)
        self.assertEqual(sec2.capacity, 400)
        self.assertTrue(sec2.is_checked)
        self.assertTrue(sec2.is_disabled)

        self.assertIn("000000-N07", parsed["checked_section_ids"])
        self.assertIn("KHSH01-N37", parsed["checked_section_ids"])

    def test_register_batch_auto_confirms_two_step_and_agreement_checkbox(self):
        from backend.adapters.tdtu_live import TDTULiveAdapter
        from backend.models import StudentProfile

        adapter = TDTULiveAdapter()
        adapter._profile = StudentProfile("626H0057", "Test", "CNSH", "HK2", "live")
        adapter._portal_meta = {"registration_open": True, "menus": {"register": "default.aspx?go=dky"}}

        page_before = """
        <form method="post" action="default.aspx?go=dky">
          <input type="hidden" name="__VIEWSTATE" value="VS_STEP1" />
          <input type="checkbox" name="ctl00$chkDaDocLuuY" value="on" />
          <input type="submit" name="ctl00$btnDangKy" value="Đăng ký" />
          <table>
            <tr>
              <td><input type="checkbox" name="chk_D01204_03" value="1" /></td>
              <td><input type="checkbox" name="wl_D01204_03" value="1" /></td>
              <td>D01204</td><td>GDTC 2 - Bóng rổ</td><td>03</td><td>15/40</td><td>0</td>
              <td>123-------------, Thứ 3, Phòng SAN1, -23456-</td>
            </tr>
          </table>
        </form>
        """
        confirm_page = """
        <form method="post" action="default.aspx?go=dky">
          <input type="hidden" name="__VIEWSTATE" value="VS_CONFIRM" />
          <input type="submit" name="ctl00$btnXacNhan" value="Xác nhận" />
        </form>
        """
        page_after = page_before.replace(
            'name="chk_D01204_03" value="1" />',
            'name="chk_D01204_03" value="1" checked="checked" />',
        )
        calls = []

        def fake_fetch(url, method="GET", form_data=None, extra_headers=None):
            calls.append((method, dict(form_data or {})))
            if method == "GET":
                return 200, page_before
            if "ctl00$btnDangKy" in (form_data or {}):
                return 200, confirm_page
            if "ctl00$btnXacNhan" in (form_data or {}):
                return 200, page_after
            return 200, page_before

        adapter._fetch_text = fake_fetch  # type: ignore[method-assign]
        res = adapter.register_batch(["D01204-N03"])
        self.assertTrue(res["success"])
        self.assertEqual(res["registered"], ["D01204-N03"])
        # Verify step 1 included agreement checkbox + target checkbox + Đăng ký, and step 2 auto-submitted Xác nhận
        post_calls = [f for m, f in calls if m == "POST"]
        self.assertEqual(len(post_calls), 2)
        self.assertEqual(post_calls[0].get("ctl00$chkDaDocLuuY"), "on")
        self.assertEqual(post_calls[0].get("chk_D01204_03"), "1")
        self.assertEqual(post_calls[1].get("ctl00$btnXacNhan"), "Xác nhận")


if __name__ == "__main__":
    unittest.main()
