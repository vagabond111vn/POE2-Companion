# PoE2 Companion

Giá Runeshape Combinations (qua RuneshapePriceChecker) + loot filter giá động + Currency flipping + zone guide cho **Path of Exile 2** (ToS-safe: không đọc memory, không gửi chuột vào game; tail `Client.txt`, ghi file `.filter`, gọi API công khai; phím duy nhất app gửi vào game là F5 → `/hideout`).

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

## Giá Runeshape (v1.4.3)
Overlay giá Expedition tự viết đã được bỏ. Giá bảng **Runeshape Combinations** do **RuneshapePriceChecker** (<https://github.com/Barragek0/RuneshapePriceChecker>) hiển thị, nhưng nó chạy ẩn như một phần của Companion, không phải app riêng.
* Bản sao nằm trong `tools\rpc` của Companion (không đưa lên Git). `Setup.bat` chép từ bản cài riêng nếu có, nếu không thì tải file zip của bản release chính thức mới nhất.
* Companion mở nó ở chế độ ẩn khi khởi động, ẩn cửa sổ dashboard của nó, và đóng nó khi Companion thoát.
* Nếu máy có bản cài riêng, Companion hỏi một lần có gỡ không và chỉ dùng trình gỡ cài đặt chính thức của app đó. Bản riêng không chạy song song được: Companion đóng nó khi overlay được mở.
* Bật/tắt và đổi League: Dashboard → Cài đặt → "Runeshape price overlay (RuneshapePriceChecker)" (bật mặc định). Trạng thái: `GET /api/runeshape`.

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
* **Giá** Currency/Unique mỗi 30 phút; **loot filter** chỉ tạo lại khi giá đổi đáng kể (đổi tier / Divine ±10% / league đổi) hoặc đủ `filter_interval_min`.
* **Gold fee** Currency Exchange làm mới từ poe2db mỗi 24 giờ (lỗi mạng thì giữ dữ liệu cũ), lưu ở `user/cache/gold_fees.json`.
* Dashboard → Tổng quan hiện thời điểm cập nhật cuối của giá / league / filter / gold fee.

## Dữ liệu người dùng (không lên Git)
`user/config.json`, `user/state.json`, `user/cache/`, `user/logs/`, `user/backups/`, `venv/`.
