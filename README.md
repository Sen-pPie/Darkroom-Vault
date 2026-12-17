# Dark Room Vault — Cloud-to-Disk Lightroom Backup Utility

**Dark Room Vault** (`dark-room-vault`, Alpha 1.0) is a PySide6 desktop application for backing up and organizing photos and videos from Adobe Lightroom Cloud (`lightroom.adobe.com`) onto a local hard drive or external SSD. It preserves your nested Lightroom Cloud folders (`collection_set`) and albums (`collection`), separates camera RAW originals from Lightroom-edited JPEGs, tracks cloud storage requirements, and supports resumable multi-worker transfers with live bandwidth throttling.

## Screenshots

| Main Sync Workspace & Animated Workers | Dry-Run Plan Preview & Built-In Changelog |
| :---: | :---: |
| ![Dark Room Vault Main Workspace](docs/screenshots/01-main-workspace.png) | ![Dark Room Vault Plan Preview and Changelog](docs/screenshots/02-plan-preview-and-changelog.png) |

---

## Key Capabilities

- **Clean Two-Step Browser Sign-In**: Launches your regular desktop Google Chrome or Microsoft Edge browser without automation flags (`--no-sandbox` / `--enable-automation` omitted) so Adobe and Google OAuth / 2FA logins work normally, then attaches over CDP to read your active Adobe IMS token and catalog ID from `sessionStorage` and Adobe API traffic.
- **Hierarchy & Subcategory Preservation**: Reconstructs nested Lightroom `collection_set` folders and `collection` albums into Windows-safe local paths (with cycle protection and duplicate-name disambiguation), plus an optional `Unsorted_No_Album` bucket for cloud assets not assigned to any album.
- **Separated Outputs**: Inside each album folder, organizes files into customizable subfolders:
  - `RAW/` — Camera RAW originals (`.CR3`, `.CR2`, `.NEF`, `.ARW`, `.DNG`, `.RAF`, `.ORF`, `.RW2`, and other RAW extensions)
  - `JPEG_Edits/` — Lightroom-edited JPEG renditions (`fullsize` → `2560` → `2048` → `1280` fallback with `HEAD` verification to skip stale links)
  - `Originals_NonRAW/` — Non-RAW originals (`.JPG`, `.HEIC`, `.PNG`, videos, etc.)
  - `Metadata/` *(optional)* — Per-asset JSON metadata sidecars
- **Photo Stack Expansion**: Automatically detects `subtype == "stack"` containers in albums and expands their underlying member assets via `/stacks/{stack_id}/assets`.
- **Cloud Storage Sensing & SSD Space Check**: Reads `/assets/count` and samples or scans `importSource.fileSize` across your catalog to display total photos/videos, original + estimated JPEG sizes, and a 10%-buffered free-space recommendation compared live against your chosen destination drive.
- **Resumable Sync & Live Speed Cap**: Writes transfers atomically via `.part` temp files, records completed transfers in a local SQLite manifest (`lightroom_manifest.db` in the destination folder), skips already-synced files on re-runs, and enforces an adjustable aggregate **Max Download Speed** (`0 = Unlimited`, `1–5000 Mbps`) across **1–8** parallel workers.
- **Visual Progress & Built-In Changelog**: Includes an animated fox/bookshelf progress strip (magnifying-glass scouting during scans, item fetching/shelving, and energy drink / chill teacup speed reactions), an 8-worker typing desk strip, persistent UI settings (`%LOCALAPPDATA%\DarkRoomVault\settings.json`), and an in-app **Changelog** viewer.

---

## Installation & Setup

### Requirements
- **Python**: `3.11+` (`requires-python = ">=3.11"`)
- **Browser**: Google Chrome or Microsoft Edge installed on the machine (Microsoft Edge is built into Windows 10/11). If neither is present, Playwright's bundled Chromium is used as a fallback (`playwright install chromium`).
- **Python Dependencies** (defined in [pyproject.toml](pyproject.toml)):
  - `httpx>=0.27.0`
  - `playwright>=1.48.0`
  - `PySide6-Essentials>=6.7.0`
  - Optional dev/build dependencies (`[project.optional-dependencies].dev`): `pytest>=8.0.0`, `pyinstaller>=6.10.0`

### Setup from Source (Windows PowerShell)

```powershell
git clone https://github.com/<your-username>/dark-room-vault.git
cd dark-room-vault
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

*(If using `uv`, run `python -m uv venv .venv` followed by `python -m uv pip install --python .venv\Scripts\python.exe -e ".[dev]"`.)*

---

## Usage

### Launching the Application

There are three ways to start **Dark Room Vault**:
- **Installed console/GUI entrypoint**:
  ```powershell
  .\.venv\Scripts\dark-room-vault.exe
  ```
- **Python module**:
  ```powershell
  .\.venv\Scripts\python.exe -m dark_room_vault.main
  ```
- **Windows launcher batch file**: Double-click [launch.bat](launch.bat).

*(Note: `dark-room-vault` is a desktop GUI application and takes no CLI flags.)*

### Step-by-Step UI Workflow

1. **Sign In & Connect**
   - Click **1. Sign In via Browser** to open `https://lightroom.adobe.com/` in Chrome/Edge and sign in normally.
   - Once your Lightroom photos are visible, click **2. Capture Session (After Login)** to save your active session token and catalog ID, then click **Load Library** (loaded automatically right after sign-in).
   - Use **Sign Out** anytime to clear your cached session (`session.json`).
2. **Select Folders & Albums (Pane 1)**
   - Filter folders/albums by name, use **Select All** / **Clear** / **Expand** / **Collapse**, and check or uncheck any nested folder or album.
   - Optionally check **Also download Unsorted photos (cloud photos not in any album)**.
3. **Choose Destination Drive / SSD (Pane 2)**
   - Enter or **Browse...** to your destination directory on a local hard drive or external SSD (remembered across restarts).
   - View live free disk space and the recommended space readout; click **Measure Exact Size** to scan exact byte totals across your entire cloud catalog.
4. **Configure Subcategories & Transfer Options (Pane 3)**
   - Toggle **Download Original RAW files** and/or **Download Edited JPEGs**, and customize the `RAW`, `JPEG_Edits`, and `Originals_NonRAW` subfolder names.
   - Toggle **Request full-res edited JPEGs (auto-fallback to 2560/2048px)**, **Resume / skip existing**, and **Save JSON metadata**.
   - Set **Parallel download workers** from `1` to `8`.
5. **Preview, Throttle & Sync (Pane 4)**
   - Click **Preview Plan (Dry Run)** to inspect target folder paths, item counts, skipped files, and pending GB in the **Plan Preview** tab before downloading.
   - Adjust **Max Download Speed** (`Unlimited` or `1–5000 Mbps`) using **− Slow Down**, the Mbps box, or **+ Speed Up** (live-adjustable mid-download).
   - Click **Start Download & Organize**, and use **Pause** / **Resume** or **Stop** anytime. Click **Changelog** in the bottom footer to view the full release history.

---

## Building Standalone Windows Executables

To package standalone Windows binaries (folder bundle `DarkRoomVault.exe`, portable `DarkRoomVault-Alpha1.0-win64.zip`, and single-file `DarkRoomVault-Alpha1.0-Standalone.exe`) with the custom fox icon:

```powershell
powershell -ExecutionPolicy Bypass -File .\build_windows.ps1
```

---

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
