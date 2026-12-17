PoE2 Companion — giá Runeshape Combinations qua RuneshapePriceChecker + loot filter giá động + zone guide (ToS-safe)
=====================================================================================
Khởi động : double-click shortcut "PoE2 Companion" trên Desktop (hoặc PoE2Companion.vbs)
Dashboard : http://127.0.0.1:7920  (tray icon -> Mở Dashboard)
Hotkeys   : F5                -> về Hideout (/hideout), chỉ khi cửa sổ PoE2 đang focus
            Ctrl+Alt+Z        -> bật/tắt Zone Guide HUD
            Ctrl+Alt+E        -> lưu món vừa soi làm "đồ đang mặc" (để so sánh)
            Ctrl+Alt+R        -> cập nhật giá + loot filter ngay
Runeshape : giá bảng Runeshape Combinations do RuneshapePriceChecker hiển thị (Companion tự mở nó khi khởi động)
Filter    : Documents\My Games\Path of Exile 2\PoE2Companion_Dynamic.filter
            (file filter gốc không bao giờ bị sửa). Trong game chọn filter này 1 lần;
            sau mỗi lần cập nhật gõ /itemfilter PoE2Companion_Dynamic để nạp lại.
Dữ liệu   : user\config.json, user\state.json, user\cache\, user\logs\app.log
Guide     : data\zones.json (sửa/thêm zone Act 5-6 tuỳ ý, rồi bấm "Nạp lại zones.json")
An toàn   : không đọc memory, không gửi chuột vào game; chỉ tail Client.txt, ghi .filter, gọi API công khai
            Phím duy nhất gửi vào game: F5 -> /hideout.
