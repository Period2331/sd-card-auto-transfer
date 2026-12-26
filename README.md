# SD 卡自動分類小工具（SD Card Auto-Transfer）

插入 SD 卡後自動偵測並跳出確認視窗，依照片／影片的**拍攝日期**建立單層 `YYYY-MM-DD` 資料夾，並讓您指定要將新建的日期資料夾放到哪裡。

- **免安裝額外套件**：純 Python 標準庫實作，已打包為獨立執行檔
- **保留 SD 卡原檔**：一律使用「複製」模式，並採用 `.sdorg_tmp` 暫存檔寫入完成後再更名，避免複製中斷產生損毀檔案
- **精準拍攝日期判斷**：支援讀取 EXIF、RAW 與影片內嵌日期，不會發生跨時區日期偏移

## 立即下載

- **Windows**：[SDCardOrganizer-v1.5.0-windows-x64.exe](https://github.com/Period2331/sd-card-auto-transfer/releases/download/v1.5.0/SDCardOrganizer-v1.5.0-windows-x64.exe)
- **macOS**：[SDCardOrganizer-v1.5.0-macos.zip](https://github.com/Period2331/sd-card-auto-transfer/releases/download/v1.5.0/SDCardOrganizer-v1.5.0-macos.zip)

> **macOS 首次開啟方式**（未經 Apple Developer 簽章，新版 macOS 已取消右鍵「打開」）：
> 1. **系統設定（不需用終端機）**：解壓後將 `SDCardOrganizer.app` 拖進「應用程式」→ 雙擊一次（跳出安全警告點「**完成**」，不要移到垃圾桶）→ 開啟 **系統設定 → 隱私權與安全性**，往下捲動點選 **「強制打開」** 並輸入密碼即可。
> 2. **終端機一行指令**（若顯示「已損毀」或找不到強制打開按鈕）：將 `SDCardOrganizer.app` 放入「應用程式」後，開啟終端機執行：
>    `xattr -cr /Applications/SDCardOrganizer.app && open /Applications/SDCardOrganizer.app`
>    （若還沒移到應用程式、留在「下載項目」，路徑改為 `~/Downloads/SDCardOrganizer.app`；或輸入 `xattr -cr ` 加上一個空白，將 `SDCardOrganizer.app` 拖進終端機按 Enter 後再雙擊開啟。）
> 3. **Apple Silicon（M1–M4）提示**：若首次啟動時系統提示安裝 Rosetta 2，點擊安裝即可執行。

## 主要功能

1. **背景自動偵測 SD 卡**：預設只觸發含有 `DCIM` 資料夾的卸除式裝置，避免一般隨身碟誤觸（可在設定中取消勾選）。
2. **確認與選擇目標位置**：偵測後立即掃描並預覽每個 `YYYY-MM-DD` 資料夾的檔案數與總大小，匯入前可自由瀏覽選擇要放的位置，也能勾選「記住此位置作為下次預設目標資料夾」。
3. **匯入前自訂資料夾名稱與預設日期格式**：支援 7 種日期格式（`YYYY-MM-DD`、`YYYY.MM.DD`、`YYYY.M.D` 如 `2026.1.3`、`YYYY-M-D`、`YYYYMMDD`、`YYYY_MM_DD`、`YYYY_M_D`），輸入日期時自動辨識格式，並可勾選「將此格式設為下次預設」（或於設定視窗調整）；同時支援改名、在日期後方加上活動備註（如 `2026.1.3(活動)`、`2026-12-26_東京旅遊`）、多日期統一加後綴、合併為單一資料夾或雙擊預覽清單個別改名。
4. **自動依 `RAW` / `JPG` 分類資料夾**（影片、PNG、HEIC 等其他格式直接放於日期／自訂資料夾下）：
   - 若目標資料夾內**已有** `RAW` / `JPG` 子資料夾（不區分大小寫），將日期資料夾放入對應類型資料夾：
     - `D:\Photos\JPG\2026-12-22\IMG_0001.JPG`
     - `D:\Photos\RAW\2026-12-22\IMG_0001.CR2`
   - 若目標資料夾內**沒有** `RAW` / `JPG` 子資料夾，自動在日期資料夾下建立 `jpg` / `raw` 子資料夾：
     - `D:\Photos\2026-12-22\jpg\IMG_0001.JPG`
     - `D:\Photos\2026-12-22\raw\IMG_0001.CR2`
5. **即時傳輸進度與速度監控**：依實際檔案容量平滑推進進度條（大影片檔寫入中途亦即時更新），同步顯示進度百分比、已傳輸／總容量、即時傳輸速度（MB/s）與預估剩餘時間；完成後顯示總傳輸量、耗時與平均速度。
6. **重複檔案保護**：預設略過同資料夾內檔名與大小完全相同的檔案；也可改為「一律自動重新命名」或「覆蓋既有檔案」。
7. **跟隨系統淺色 / 深色模式**：自動偵測 Windows / macOS 系統外觀（含 Windows 深色標題列），並在系統切換深淺色時即時套用。
8. **整頁捲動與高 DPI 支援**：視窗縮小時可透過滑鼠滾輪或右側捲軸整頁上下捲動，文字會自動換行不裁切。
9. **內建檢查更新與一鍵原地更新**：啟動時自動檢查 GitHub Releases 是否有新版本，也可從選單點選「檢查更新...」一鍵更新並自動重啟；Windows 會自動歸位安裝至 `%LOCALAPPDATA%\SDCardOrganizer\SDCardOrganizer.exe`、自動新增至開始功能表（可選建立桌面捷徑）並刪除舊版執行檔，全程保留原有設定與目標路徑。
10. **系統匣右鍵選單／macOS 圓角控制面板**（macOS 內建現代化卡片介面，即時顯示監聽狀態與預設目標資料夾）：
   - 手動掃描資料夾 / 裝置...
   - 開啟上次目標資料夾
   - 暫停 / 恢復自動偵測
   - 設定...（雙擊系統匣圖示也可開啟）
   - 檢查更新...
   - 開啟紀錄檔
   - 結束程式

## 使用方式

1. 下載並啟動程式（Windows 執行 `SDCardOrganizer.exe`；macOS 解壓後開啟 `SDCardOrganizer.app`）。
2. 第一次啟動會自動開啟「設定」視窗，您可以在裡面：
   - 設定預設目標資料夾
   - 勾選「開機時自動啟動」
   - 調整是否僅偵測含有 `DCIM` 資料夾的裝置
   - 調整重複檔案處理方式與支援副檔名
3. 平常只要插上 SD 卡，就會自動跳出確認視窗；在 Windows 右下角系統匣對圖示按右鍵可開啟選單。

## 支援格式

- **照片**：`.jpg`, `.jpeg`, `.png`, `.heic`, `.heif`, `.tif`, `.tiff`, `.webp`
- **RAW**：`.cr2`, `.cr3`, `.nef`, `.arw`, `.dng`, `.raf`, `.orf`, `.rw2`, `.pef`, `.srw`, `.3fr`
- **影片**：`.mp4`, `.mov`, `.m4v`, `.avi`, `.mts`, `.m2ts`, `.mkv`, `.3gp`, `.insv`

## 拍攝日期判定順序

1. **JPEG / RAW (`CR2`, `NEF`, `ARW`, `DNG`, `ORF`, `PEF`, `SRW`, `RW2`, `TIFF`, `3FR`, `RAF`)**：讀取 EXIF `DateTimeOriginal` → `DateTimeDigitized` → IFD0 `DateTime`。
2. **Canon `CR3` / `HEIC` / `HEIF` / `MP4` / `MOV` / `M4V` / `3GP` / `INSV`**：
   - 優先讀取 CR3 內嵌 EXIF（`CMT2` / `CMT1`）
   - 其次讀取 QuickTime `©day` / ISO 8601 本地時間字串（保留拍攝當地日期）
   - 再其次讀取 `mvhd` 建立時間並轉換為本機時區日期
3. **後備機制**：若檔案沒有中繼資料或日期異常（例如 `0000:00:00 00:00:00`），自動退回使用檔案修改時間（`mtime`）。

## 常見問題

- **插卡沒反應？**
  - 確認右下角系統匣沒有設為「暫停自動偵測」。
  - 如果該 SD 卡不是相機卡（沒有 `DCIM` 資料夾），請在設定中取消勾選「僅自動偵測含有 DCIM 資料夾的卸除式裝置」，或從右鍵選單使用「手動掃描資料夾 / 裝置...」。
  - 可透過右鍵選單的「開啟紀錄檔」查看 `sd_organizer.log` 偵測紀錄。
- **開機自動啟動的位置**：
  - Windows：寫入於 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 下的 `SDCardOrganizer` 機碼，取消勾選後儲存即會自動移除。
  - macOS：建立 `~/Library/LaunchAgents/com.sdcardorganizer.app.plist`，取消勾選後儲存即會自動移除。
- **移動執行檔或專案資料夾後無法開機啟動？**
  - 重新啟動程式並進入設定重新儲存一次即可更新啟動路徑。

## 更新紀錄

- [完整更新紀錄（CHANGELOG.md）](CHANGELOG.md)
- [所有版本發佈（GitHub Releases）](https://github.com/Period2331/sd-card-auto-transfer/releases)

## 開發者 / 自行打包說明

### 從原始碼啟動（Python 3.12+）
- Windows：雙擊 [start.bat](start.bat)（或 `start.bat --settings` 直接開啟設定視窗）
- macOS / Linux：`python3 main.py`

### Windows 打包成單一 `.exe`
執行 [build_win.bat](build_win.bat)，會自動產生圖示、確認 PyInstaller 已安裝，並輸出 `dist/SDCardOrganizer.exe`。

### macOS 打包成 `.app`
PyInstaller 必須在對應的作業系統上進行打包，因此可使用以下任一方式：
1. **在 Mac 上本地打包**：執行 [build_mac.sh](build_mac.sh)：
   ```bash
   chmod +x build_mac.sh
   ./build_mac.sh
   ```
   完成後會輸出 `dist/SDCardOrganizer-macOS.zip`（內含 `SDCardOrganizer.app`）。
2. **使用 GitHub Actions 雲端自動打包**：前往 **Actions → Build Executables → Run workflow**（或推送 `v*` tag），即可同時自動產出 Windows 與 macOS 執行檔（設定檔位於 [.github/workflows/build.yml](.github/workflows/build.yml)）。
