# PoE2 Companion

Giá Runeshape Combinations ngay trong game + Currency flipping + zone guide cho **Path of Exile 2**. ToS-safe: không đọc memory, không gửi chuột vào game; chỉ đọc `Client.txt`, chụp vùng màn hình của bảng Runeshape và gọi API công khai. Lệnh duy nhất gửi vào game là `/hideout`, mỗi lần bạn bấm F5.

## Cài đặt
1. Cần Python 3.10+ (Windows). Clone / tải repo về, ví dụ `C:\PoE2Companion`.
2. Chạy `Setup.bat` (tạo `venv` + cài `requirements.txt`).
3. Mở `PoE2Companion.vbs` (chạy ẩn, có tray icon). Dashboard: <http://127.0.0.1:7920>.

## Hotkeys
| Phím | Việc |
|---|---|
| **F5** | về Hideout: app gửi Enter, `/hideout`, Enter vào chat (chỉ khi cửa sổ PoE2 đang focus; ngoài game F5 vẫn là refresh). Chống bấm lặp 0.8s, không dùng clipboard |
| Ctrl+Alt+Z | bật/tắt Zone Guide HUD |
| Ctrl+Alt+R | cập nhật giá ngay |

Đổi phím trong Dashboard có hiệu lực ngay khi lưu. Nếu phím đang bị app khác giữ, Dashboard (mục Hotkeys) ghi rõ và app tự thử lại mỗi 2 giây.

## Giá Runeshape
Mở bảng **Runeshape Combinations** trong game: giá hiện bên phải từng dòng, dòng đắt nhất có dấu ★. Không cần cài thêm, bấm phím hay căn khung.
* Cách làm: chụp vùng bảng → đọc chữ bằng OCR có sẵn của Windows → tra trong giá app đã tải → ghi giá cạnh bảng.
* **Skill / Support** không có trên trang giá nào, nên app tra giá người bán đang rao trên trang trade của GGG: "~50 Ex (rao)". Lần đầu gặp một gem hiện "đang tra…" (GGG giới hạn số lần tra, bảng nhiều gem mất chừng một hai phút), sau đó nhớ 4 giờ. "chưa ai rao" = không có người bán.
* Verisium Pile ghi giá mỗi cái. "chưa có giá" = không tìm thấy trong dữ liệu giá.
* Bật/tắt: Dashboard → Cài đặt, hoặc menu ở khay hệ thống. Game phải ở chế độ Windowed / Windowed Fullscreen, tiếng Anh.

## Tự cập nhật code (GitHub)
* 15 giây sau khi mở và mỗi 6 giờ app đọc `version.json` trên nhánh `main` của repo (`update_repo` trong `user/config.json`, mặc định `vagabond111vn/POE2-Companion`).
* Có bản mới → banner trên Dashboard + thông báo tray (**Cập nhật & Khởi động lại**). App **tự cập nhật** (mặc định bật từ v1.4.6): tải bản mới, chạy test của bản đó trong thư mục tạm, backup, cài rồi tự mở lại sau khoảng 15 giây. Game đang mở thì hoãn, thử lại mỗi 10 phút. Test lỗi thì giữ bản cũ. Tắt: Dashboard → bỏ tick "Tự cập nhật + khởi động lại".
* **git mode** (nếu `.git` + `git` có sẵn): `git fetch` → `git merge --ff-only`. **zip mode** (cài thường): GitHub API + zipball.
* Repo **private**: tạo fine-grained token (quyền *Contents: Read-only*) rồi dán vào Dashboard → Cập nhật ứng dụng → Token (lưu ở `user/config.json`, không bao giờ lên GitHub).
* Trước mỗi lần cập nhật: backup `app/ data/ launcher` vào `user/backups/update_<time>/` (giữ 5 bản). Chỉ ghi đè `app/`, `data/`, `assets/`, `version.json`, `requirements.txt`, launcher; **`user/` (config, state, cache, log) không bao giờ bị đụng**. File trong `data/` bạn đã tự sửa (vd `zones.json`) được giữ, bản mới lưu cạnh dạng `.upstream`.
* `requirements.txt` đổi → tự `pip install -r`. Xong app tự khởi động lại qua `PoE2Companion.vbs`.
* git mode có sửa đổi/commit riêng làm merge lỗi → app báo lỗi và dừng, không chép đè code.
* API (POST cần `Content-Type: application/json`): `GET /api/update/status`, `POST /api/update/check`, `POST /api/update/apply`, `POST /api/update/config`.

## Tự cập nhật dữ liệu (nền)
* **League**: dò league mới (GGG trade2 + poe.ninja) khi mở và mỗi 6 giờ; `league = "auto"` tự theo league mới, league cố định đã kết thúc sẽ tự chuyển về auto.
* **Giá** Currency/Unique mỗi 30 phút (đổi được ở Cài đặt).
* **Mất mạng**: lỗi kết nối tạm thời được thử lại; nhóm giá nào vẫn lỗi thì giữ giá cũ tối đa 6 giờ (đánh dấu "giá cũ" ở tab Giá thị trường).
* **Gold fee** Currency Exchange làm mới từ poe2db mỗi 24 giờ (lỗi mạng thì giữ dữ liệu cũ), lưu ở `user/cache/gold_fees.json`.
* Dashboard → Tổng quan hiện thời điểm cập nhật cuối của giá / league / gold fee.

## Dữ liệu người dùng (không lên Git)
`user/config.json`, `user/state.json`, `user/cache/`, `user/logs/`, `user/backups/`, `venv/`.
