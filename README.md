# PoE2 Companion

Overlay giá Expedition (Runeshape Combinations) + loot filter giá động + Currency flipping + zone guide cho **Path of Exile 2** (ToS-safe: không đọc memory, không gửi chuột vào game; chỉ đọc màn hình bằng Windows OCR khi bảng Runeshape Combinations mở, tail `Client.txt`, ghi file `.filter`, gọi API công khai; phím duy nhất app gửi vào game là F5 → `/hideout`).

## Cài đặt
1. Cần Python 3.10+ (Windows). Clone / tải repo về, ví dụ `C:\PoE2Companion`.
2. Chạy `Setup.bat` (tạo `venv` + cài `requirements.txt`).
3. Mở `PoE2Companion.vbs` (chạy ẩn, có tray icon). Dashboard: <http://127.0.0.1:7920>.

## Hotkeys
| Phím | Việc |
|---|---|
| **F5** | về Hideout: app gửi Enter, `/hideout`, Enter vào chat (chỉ khi cửa sổ PoE2 đang focus; ngoài game F5 vẫn là refresh). Chống bấm lặp 0.8s, không dùng clipboard |
| Ctrl+Alt+Z | bật/tắt Zone Guide HUD |
| Ctrl+Alt+E | lưu món vừa soi làm "đồ đang mặc" |
| Ctrl+Alt+R | cập nhật giá + loot filter ngay |

## Giá Expedition tự động (v1.4.0)
Tính năng soi giá Ctrl+D đã được gỡ bỏ (v1.4.0). Thay vào đó:
* Click vào **Verisium Remnant** → khi bảng **Runeshape Combinations** mở, app tự hiện giá từng phần thưởng ngay cạnh bảng (tổng = giá 1 cái × số lượng, kèm giá/cái nếu > 1), **★** = lựa chọn đáng tiền nhất. Không cần bấm phím. Đóng bảng / rời game → giá tự ẩn.
* Đọc bảng bằng **Windows OCR** có sẵn (PowerShell `Windows.Media.Ocr`, không cần cài thêm). Chỉ chạy khi PoE 2 đang focus: quét nhanh sau khi bạn click trong game + quét nền mỗi 6 giây; nhớ vị trí bảng để lần sau chỉ đọc vùng nhỏ. Overlay của app bị loại khỏi ảnh chụp màn hình nên không tự đọc lại chính nó.
* Giá lấy từ cache sẵn có (GGG Currency Exchange → poe.ninja / poe2scout), không gọi thêm trade2. "Unique ngẫu nhiên" / "Currency ngẫu nhiên" không có giá cố định.
* Bật/tắt: Dashboard → Cài đặt, hoặc menu tray. Trạng thái: `GET /api/expedition` (dòng đọc được, giá, OCR ms). Ảnh bảng lần gần nhất: `user/cache/exp_last_panel.png`.

## Tự cập nhật code (GitHub)
* 15 giây sau khi mở và mỗi 6 giờ app đọc `version.json` trên nhánh `main` của repo (`update_repo` trong `user/config.json`, mặc định `vagabond111vn/POE2-Companion`).
* Có bản mới → banner trên Dashboard + thông báo tray (**Cập nhật & Khởi động lại**). Bật `auto_apply_update` để app tự cập nhật (không làm khi đang focus game).
* **git mode** (nếu `.git` + `git` có sẵn): `git fetch` → `git merge --ff-only`. **zip mode** (cài thường): GitHub API + zipball.
* Repo **private**: tạo fine-grained token (quyền *Contents: Read-only*) rồi dán vào Dashboard → Cập nhật ứng dụng → Token (lưu ở `user/config.json`, không bao giờ lên GitHub).
* Trước mỗi lần cập nhật: backup `app/ data/ launcher` vào `user/backups/update_<time>/` (giữ 5 bản). Chỉ ghi đè `app/`, `data/`, `assets/`, `version.json`, `requirements.txt`, launcher; **`user/` (config, state, cache, log) không bao giờ bị đụng**. File trong `data/` bạn đã tự sửa (vd `zones.json`) được giữ, bản mới lưu cạnh dạng `.upstream`.
* `requirements.txt` đổi → tự `pip install -r`. Xong app tự khởi động lại qua `PoE2Companion.vbs`.
* API: `GET /api/update/status`, `POST /api/update/check`, `POST /api/update/apply`, `POST /api/update/config`.

## Tự cập nhật dữ liệu (nền)
* **League**: dò league mới (GGG trade2 + poe.ninja) khi mở và mỗi 6 giờ; `league = "auto"` tự theo league mới, league cố định đã kết thúc sẽ tự chuyển về auto.
* **Giá** Currency/Unique mỗi 30 phút; **loot filter** chỉ tạo lại khi giá đổi đáng kể (đổi tier / Divine ±10% / league đổi) hoặc đủ `filter_interval_min`.
* **Gold fee** Currency Exchange làm mới từ poe2db mỗi 24 giờ (lỗi mạng thì giữ dữ liệu cũ), lưu ở `user/cache/gold_fees.json`.
* Dashboard → Tổng quan hiện thời điểm cập nhật cuối của giá / league / filter / gold fee.

## Dữ liệu người dùng (không lên Git)
`user/config.json`, `user/state.json`, `user/cache/`, `user/logs/`, `user/backups/`, `venv/`.
