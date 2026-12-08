# TDTU AutoReg — Web App Tự Động Đăng Ký Môn Học (Đại học Tôn Đức Thắng)

Ứng dụng web chạy cục bộ (local-first) giúp sinh viên **Đại học Tôn Đức Thắng (TDTU)** chọn môn học, thiết lập yêu cầu **Ca học (Ca 1–Ca 5)** & **Thứ muốn học/nghỉ**, tự động ghép Thời khóa biểu tối ưu không trùng lịch (kể cả Lý thuyết + Tổ Thực hành) và tự động đăng ký / săn chỗ trống theo thời gian thực.

---

## Tính năng chính
- **Chuẩn lịch học TDTU (Ca 1 – Ca 5):**
  - Ca 1: `06:50 – 09:15` (Tiết 1–3)
  - Ca 2: `09:25 – 11:50` (Tiết 4–6)
  - Ca 3: `12:30 – 14:55` (Tiết 7–9)
  - Ca 4: `15:05 – 17:30` (Tiết 10–12)
  - Ca 5: `17:45 – 21:00` (Tiết 13–15)
- **Xếp lịch thông minh (Smart Scheduler):** Chống trùng lịch giữa các môn, giữa Lý thuyết & Tổ thực hành, và tránh trùng các môn đã đăng ký sẵn. Hỗ trợ 4 chiến lược: *Học dồn ít ngày*, *Tránh Ca 1 sáng sớm*, *Ưu tiên lớp còn nhiều chỗ*, *Cân bằng*.
- **Tự động đăng ký + Fallback + Auto-Sniper:** Tự động gửi lệnh đăng ký tuần tự; nếu lớp vừa đầy sẽ tự chuyển sang nhóm dự phòng khớp Ca/Thứ hoặc tự động canh săn chỗ cho đến khi đăng ký thành công (có nút **Dừng khẩn cấp** và log thời gian thực qua SSE).
- **2 chế độ hoạt động:**
  1. **Mô phỏng TDTU (Sandbox):** Chạy thử ngay lập tức với 12 môn TDTU mẫu (nhiều Nhóm/Tổ, có nút *Giả lập SV nhả chỗ* để kiểm thử Auto-Sniper).
  2. **TDTU Live:** Kết nối trực tiếp từ máy bạn tới `stdportal.tdtu.edu.vn` / cổng ĐKMH bằng MSSV+Mật khẩu hoặc dán Session Cookie (không lưu mật khẩu ra đĩa, giới hạn chu kỳ retry tối thiểu 2 giây để bảo vệ tài khoản).

---

## Cách chạy nhanh
Yêu cầu: **Python 3.10+** (không cần cài thêm thư viện ngoài / không cần `pip` hay `npm`).

```bash
python3 server.py
```

Sau đó mở trình duyệt tại: **http://127.0.0.1:8000**

Tuỳ chọn đổi cổng (không dùng cổng hệ thống 45157/45158):
```bash
python3 server.py --port 8080
```

---

## Deploy online 24/7 miễn phí lên Render.com (có HTTPS)
Dự án đã có sẵn file [render.yaml](render.yaml) và tự động nhận biến môi trường `PORT` + cookie `Secure` khi chạy sau HTTPS:
1. Tạo 1 repository mới trên **GitHub** (vd: `dkmh-flash-tdtu`) và đẩy thư mục dự án lên:
   ```bash
   git remote add origin https://github.com/<username>/dkmh-flash-tdtu.git
   git push -u origin main
   ```
2. Vào **https://dashboard.render.com** → bấm **New +** → chọn **Blueprint** → chọn repo `dkmh-flash-tdtu` vừa tạo.
3. Bấm **Apply** → đợi ~30 giây là có ngay link HTTPS **`https://dkmh-flash-tdtu.onrender.com`** chia sẻ cho bạn bè dùng mọi lúc mọi nơi!

---

## Chạy bộ kiểm thử tự động
```bash
python3 -m unittest discover -s tests -p "test_*.py" -v
```

---

## Cách kết nối vào cổng thật TDTU khi đến đợt ĐKMH
1. Chuyển công tắc trên góc phải sang **TDTU Live**.
2. Bấm **Cấu hình Live** (hoặc chỉnh trực tiếp file `config/tdtu_live.json`) để cập nhật đúng `dkmh_base_url` và các đường dẫn API của học kỳ hiện tại.
3. Đăng nhập bằng MSSV + Mật khẩu, **hoặc** đăng nhập `stdportal.tdtu.edu.vn` trên trình duyệt rồi copy `Cookie` phiên làm việc dán vào ô *Session Cookie* (khuyên dùng nếu trường bật SSO/CAPTCHA).

---

## Cấu trúc dự án
```
tdtu-auto-reg/
├── server.py                      # Entry point chạy local HTTP server
├── config/tdtu_live.json          # Cấu hình endpoint cổng thật TDTU
├── backend/
│   ├── models.py                  # Mô hình dữ liệu Ca 1-5, Môn, Nhóm/Tổ, TKB
│   ├── scheduler.py               # Lõi xếp lịch tối ưu (Branch-and-Bound)
│   ├── runner.py                  # Auto-Reg Runner, Fallback & Auto-Sniper SSE
│   ├── api.py                     # ThreadingHTTPServer REST API + SSE
│   └── adapters/
│       ├── base.py                # Giao diện PortalAdapter (dễ mở rộng trường khác)
│       ├── tdtu_sandbox.py        # Bộ mô phỏng cổng TDTU
│       └── tdtu_live.py           # Bộ kết nối thật cổng TDTU
├── frontend/
│   ├── index.html                 # Giao diện 3 bước + TKB lưới T2-T7 × Ca 1-5
│   ├── styles.css                 # Giao diện responsive chuẩn màu TDTU
│   └── app.js                     # Logic Frontend ES6 + SSE real-time
└── tests/                         # Unit & Integration tests
```
