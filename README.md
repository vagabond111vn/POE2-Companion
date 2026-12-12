# PoE2 Companion

Overlay soi giá (kiểu Exiled Exchange 2) + loot filter giá động + zone guide cho **Path of Exile 2** (ToS-safe: không đọc memory, không gửi chuột vào game; chỉ gửi Ctrl+C khi bạn bấm Ctrl+D để soi giá, không quét màn hình — chỉ đọc clipboard sau khi bạn bấm Ctrl+C, tail `Client.txt`, ghi file `.filter`, gọi API công khai).

## Cài đặt
1. Cần Python 3.10+ (Windows). Clone / tải repo về, ví dụ `C:\PoE2Companion`.
2. Chạy `Setup.bat` (tạo `venv` + cài `requirements.txt`).
3. Mở `PoE2Companion.vbs` (chạy ẩn, có tray icon). Dashboard: <http://127.0.0.1:7920>.

## Hotkeys
| Phím | Việc |
|---|---|
| **Ctrl+D** trên item | soi giá (chỉ khi cửa sổ PoE2 đang focus): app gửi Ctrl+C để copy item rồi hiện popup. Ngoài game Ctrl+D không bị chiếm |
| **F5** | về Hideout: app gửi Enter, `/hideout`, Enter vào chat (chỉ khi cửa sổ PoE2 đang focus; ngoài game F5 vẫn là refresh). Chống bấm lặp 0.8s, không dùng clipboard |
| Ctrl+Alt+Z | bật/tắt Zone Guide HUD |
| Ctrl+Alt+E | lưu món vừa soi làm "đồ đang mặc" |
| Ctrl+Alt+R | cập nhật giá + loot filter ngay |
| Esc / click | đóng popup |

## Popup soi giá (v1.3)
Rê chuột vào item → **Ctrl+D**: popup tối giản hiện ngay giá bulk (poe.ninja) rồi tự cập nhật giá **live trade2**:
* Giá lớn theo Ex + Div, dải giá, số listing đang bán, nguồn (Live Trade2 / poe.ninja / Tham khảo).
* Bảng listing live (giá · iLvl/trạng thái · đăng cách đây · ⚡ Mua ngay / Whisper), mỗi tài khoản 1 dòng.
* Rare/Magic/Unique: tick mod để lọc (map sang `/api/trade2/data/stats`, min = 80% roll), Corrupted / iLvl / Base; tự tìm lại sau ~1.5 giây hoặc bấm **Tìm theo mod**.
* Currency / Runes / Soul Cores...: giá 1 cái + giá cả stack + listing từ trade2 exchange.
* Unique: mod nào roll >= 85% khoảng (min-max) sẽ tự tick (nhãn **MAX** / %), filter min = ngưỡng 85% khoảng roll. Khoảng roll lấy từ chính listing trade2 (lưu ở `user/cache/unique_rolls.json`) hoặc từ text Ctrl+Alt+C; lần đầu gặp unique mới sẽ tự tìm lại 1 lần sau khi có dữ liệu roll.
* **Mở Trade ↗** mở đúng trang tìm kiếm trên trade2, **Làm mới** bỏ qua cache.
* Tự đóng: rê chuột ra >90px khỏi item (trừ khi đang trong popup), click ngoài, Esc hoặc rời cửa sổ PoE 2.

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
