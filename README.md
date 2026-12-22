# SD 卡自動分類小工具（SD Card Auto-Transfer）

插入 SD 卡後自動偵測並跳出確認視窗，依照片／影片的**拍攝日期**建立單層 `YYYY-MM-DD` 資料夾，並讓您指定要將新建的日期資料夾放到哪裡。

## 立即下載（免安裝 Python）

- **Windows（單一 `.exe`）**
  - [一鍵下載最新版 `SDCardOrganizer.exe`（GitHub Release）](https://github.com/Period2331/sd-card-auto-transfer/releases/latest/download/SDCardOrganizer.exe)
  - 或直接於 `main` 分支取得：[releases/SDCardOrganizer.exe](releases/SDCardOrganizer.exe)
- **macOS（`.app` 壓縮檔）**
  - [一鍵下載最新版 `SDCardOrganizer-macOS.zip`（GitHub Release）](https://github.com/Period2331/sd-card-auto-transfer/releases/latest/download/SDCardOrganizer-macOS.zip)
  - 或直接於 `main` 分支取得：[releases/SDCardOrganizer-macOS.zip](releases/SDCardOrganizer-macOS.zip)

> **macOS 首次開啟提示**：由於未經 Apple Developer 簽章，解壓後第一次開啟若跳出「無法驗證開發者」，請於 Finder 對 `SDCardOrganizer.app` 按右鍵 → **打開**，或在終端機執行 `xattr -cr SDCardOrganizer.app` 後再開啟。

---

- **純 Python 標準庫實作**：無需安裝任何第三方套件（支援 Python 3.12）
- **保留 SD 卡原檔**：一律使用「複製」模式，並採用 `.sdorg_tmp` 暫存檔寫入完成後再更名，避免複製中斷產生損毀檔案
- **精準拍攝日期判斷**：支援讀取 EXIF、RAW 與影片內嵌日期，不會發生跨時區日期偏移

## 主要功能

1. **背景自動偵測 SD 卡**：預設只觸發含有 `DCIM` 資料夾的卸除式裝置，避免一般隨身碟誤觸（可在設定中取消勾選）。
2. **確認與選擇目標位置**：偵測後立即掃描並預覽每個 `YYYY-MM-DD` 資料夾的檔案數與總大小，匯入前可自由瀏覽選擇要放的位置，也能勾選「記住此位置作為下次預設目標資料夾」。
3. **單層日期資料夾結構**：例如選擇 `D:\Photos`，會自動建立：
   - `D:\Photos\2026-12-20\IMG_0001.JPG`
   - `D:\Photos\2026-12-22\DSC_0015.ARW`
4. **自動偵測 `RAW` / `JPG` 分類資料夾**：若目標資料夾內已存在名為 `RAW` 或 `JPG` 的子資料夾（不區分大小寫），會自動將新建的 `YYYY-MM-DD` 日期資料夾依檔案類型放入對應資料夾（其他格式如影片、PNG、HEIC 仍直接放於目標資料夾下的 `YYYY-MM-DD`）：
   - `D:\Photos\JPG\2026-12-22\IMG_0001.JPG`
   - `D:\Photos\RAW\2026-12-22\IMG_0001.CR2`
5. **重複檔案保護**：預設略過同資料夾內檔名與大小完全相同的檔案；也可改為「一律自動重新命名」或「覆蓋既有檔案」。
6. **跟隨系統淺色 / 深色模式**：自動偵測 Windows / macOS 系統外觀（含 Windows 深色標題列），並在系統切換深淺色時即時套用。
7. **整頁捲動與高 DPI 支援**：視窗縮小時可透過滑鼠滾輪或右側捲軸整頁上下捲動，文字會自動換行不裁切。
8. **系統匣右鍵選單**（macOS 為精簡控制視窗）：
   - 手動掃描資料夾 / 裝置...
   - 開啟上次目標資料夾
   - 暫停 / 恢復自動偵測
   - 設定...（雙擊系統匣圖示也可開啟）
   - 開啟紀錄檔
   - 結束程式

## 啟動方式

- **單一執行檔（Windows 免安裝 Python）**：直接雙擊 `dist\SDCardOrganizer.exe` 即可使用與分享。
- **原始碼啟動（Windows）**：雙擊執行 [start.bat](file:///C:/Users/tais4/.gemini/antigravity/scratch/sd-card-organizer/start.bat) 即可靜默啟動並常駐於右下角系統匣。

第一次啟動時會自動開啟「設定」視窗，您可以在裡面：
- 設定預設目標資料夾
- 勾選「開機時自動啟動」
- 調整是否僅偵測含有 `DCIM` 資料夾的裝置
- 調整重複檔案處理方式與支援副檔名

若想直接開啟設定視窗，可在命令列執行：

```bat
start.bat --settings
```

## 打包與跨平台（Windows / macOS）

### Windows 打包成單一 `.exe`
執行專案根目錄的 [build_win.bat](file:///C:/Users/tais4/.gemini/antigravity/scratch/sd-card-organizer/build_win.bat)，會自動產生 `assets\sd_icon.ico`、確認 PyInstaller 已安裝，並輸出：
- `dist\SDCardOrganizer.exe`

### macOS 打包成 `.app`
PyInstaller 必須在對應的作業系統上進行打包，因此無法直接在 Windows 上產出 Mac 執行檔，您可使用以下任一方式：
1. **在 Mac 上本地打包**：將此專案複製到 Mac，執行：
   ```bash
   chmod +x build_mac.sh
   ./build_mac.sh
   ```
   完成後會輸出 `dist/SDCardOrganizer-macOS.zip`（內含 `SDCardOrganizer.app`）。
2. **使用 GitHub Actions 雲端自動打包**：將此專案推送至 GitHub 後，前往 **Actions → Build Executables → Run workflow**（或推送 `v*` tag），即可同時自動產出 `SDCardOrganizer-Windows` 與 `SDCardOrganizer-macOS` 兩個下載檔（設定檔位於 [.github/workflows/build.yml](file:///C:/Users/tais4/.gemini/antigravity/scratch/sd-card-organizer/.github/workflows/build.yml)）。

> **提示（macOS 首次開啟未簽章 app）**：若出現「無法驗證開發者」，請於 Finder 對 `SDCardOrganizer.app` 按右鍵 → **打開**，或於終端機執行 `xattr -cr SDCardOrganizer.app` 後再開啟。

## 支援格式

- **照片**：`.jpg`, `.jpeg`, `.png`, `.heic`, `.heif`, `.tif`, `.tiff`, `.webp`
- **RAW**：`.cr2`, `.cr3`, `.nef`, `.arw`, `.dng`, `.raf`, `.orf`, `.rw2`, `.pef`, `.srw`, `.3fr`
- **影片**：`.mp4`, `.mov`, `.m4v`, `.avi`, `.mts`, `.m2ts`, `.mkv`, `.3gp`, `.insv`

## 拍攝日期判定順序

1. **JPEG / RAW (CR2, NEF, ARW, DNG, ORF, PEF, SRW, RW2, TIFF, 3FR, RAF)**：讀取 EXIF `DateTimeOriginal` → `DateTimeDigitized` → IFD0 `DateTime`。
2. **Canon CR3 / HEIC / HEIF / MP4 / MOV / M4V / 3GP / INSV**：
   - 優先讀取 CR3 內嵌 EXIF (`CMT2` / `CMT1`)
   - 其次讀取 QuickTime `©day` / ISO 8601 本地時間字串（保留拍攝當地日期）
   - 再其次讀取 `mvhd` 建立時間並轉換為本機時區日期
3. **後備機制**：若檔案沒有中繼資料或日期異常（例如 `0000:00:00 00:00:00`），自動退回使用檔案修改時間 (`mtime`)。

## 常見問題

- **插卡沒反應？**
  - 確認右下角系統匣沒有設為「暫停自動偵測」。
  - 如果該 SD 卡不是相機卡（沒有 `DCIM` 資料夾），請在設定中取消勾選「僅自動偵測含有 DCIM 資料夾的卸除式裝置」，或從右鍵選單使用「手動掃描資料夾 / 裝置...」。
  - 可透過右鍵選單的「開啟紀錄檔」查看 `sd_organizer.log` 偵測紀錄。
- **開機自動啟動的位置**：
  - 寫入於 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 下的 `SDCardOrganizer` 機碼，取消勾選後儲存即會自動移除。
- **移動專案資料夾後無法開機啟動？**
  - 重新打開 `start.bat` 並進入設定重新儲存一次即可更新啟動路徑。
