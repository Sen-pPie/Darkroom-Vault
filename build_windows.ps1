$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$Py = ".\.venv\Scripts\python.exe"

Write-Host "1/5 Generating Dark Room Vault fox application icon..."
& $Py .\scripts\make_icon.py

Write-Host "2/5 Cleaning previous build artifacts..."
if (Test-Path ".\build") { Remove-Item -Recurse -Force ".\build" }
if (Test-Path ".\dist") { Remove-Item -Recurse -Force ".\dist" }

Write-Host "3/5 Building standalone folder bundle (Alpha 2.0)..."
& $Py -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --onedir `
    --name "DarkRoomVault" `
    --icon ".\assets\dark_room_vault.ico" `
    --version-file ".\scripts\file_version_info.txt" `
    --add-data ".\assets\dark_room_vault.ico;assets" `
    --collect-all "playwright" `
    --hidden-import "dark_room_vault" `
    --paths ".\src" `
    ".\src\dark_room_vault\main.py"

$ReleaseDir = ".\dist\DarkRoomVault-Alpha2.0"
Rename-Item -Path ".\dist\DarkRoomVault" -NewName "DarkRoomVault-Alpha2.0"

$ShortcutScript = @'
Set sh = CreateObject("WScript.Shell")
Set fs = CreateObject("Scripting.FileSystemObject")
here = fs.GetParentFolderName(WScript.ScriptFullName)
desk = sh.SpecialFolders("Desktop")
Set sc = sh.CreateShortcut(desk & "\Dark Room Vault (Alpha 2.0).lnk")
sc.TargetPath = here & "\DarkRoomVault.exe"
sc.WorkingDirectory = here
sc.IconLocation = here & "\DarkRoomVault.exe,0"
sc.Save
MsgBox "Desktop shortcut created for Dark Room Vault (Alpha 2.0)!", 64, "Dark Room Vault"
'@
Set-Content -Path "$ReleaseDir\Create_Desktop_Shortcut.vbs" -Value $ShortcutScript -Encoding ASCII

$ReadmeText = @'
Dark Room Vault (Alpha 2.0)
===========================

How to Run:
1. Double-click DarkRoomVault.exe (no Python installation required), or run DarkRoomVault-Alpha2.0-Standalone.exe directly from anywhere.
2. Optional: Double-click Create_Desktop_Shortcut.vbs to place a shortcut with the fox icon on your Desktop.
3. Click "1. Sign In via Browser" to sign into Adobe Lightroom in Chrome or Microsoft Edge, then click "2. Capture Session (After Login)".

Notes:
- Requires Google Chrome or Microsoft Edge installed on the Windows PC (Microsoft Edge is built into Windows 10/11).
- Settings and session cache are stored in %LOCALAPPDATA%\DarkRoomVault (with automatic fallback to legacy LightroomOrganizer data if present).
'@
Set-Content -Path "$ReleaseDir\README.txt" -Value $ReadmeText -Encoding UTF8

Write-Host "4/5 Creating portable ZIP and single-file standalone EXE (Alpha 2.0)..."
Compress-Archive -Path "$ReleaseDir\*" -DestinationPath ".\dist\DarkRoomVault-Alpha2.0-win64.zip" -Force

& $Py -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --onefile `
    --name "DarkRoomVault-Alpha2.0-Standalone" `
    --icon ".\assets\dark_room_vault.ico" `
    --version-file ".\scripts\file_version_info.txt" `
    --add-data ".\assets\dark_room_vault.ico;assets" `
    --collect-all "playwright" `
    --hidden-import "dark_room_vault" `
    --paths ".\src" `
    ".\src\dark_room_vault\main.py"

Write-Host "5/5 Creating clean GitHub source ZIP..."
$GitHubStaging = ".\build\_github_source_stage\dark-room-vault"
if (Test-Path ".\build\_github_source_stage") { Remove-Item -Recurse -Force ".\build\_github_source_stage" }
New-Item -ItemType Directory -Force -Path $GitHubStaging | Out-Null

$RootFiles = @(".gitignore", "CHANGELOG.md", "LICENSE", "README.md", "build_windows.ps1", "launch.bat", "pyproject.toml")
foreach ($f in $RootFiles) {
    if (Test-Path ".\$f") { Copy-Item ".\$f" -Destination "$GitHubStaging\$f" -Force }
}
foreach ($d in @("assets", "docs\screenshots", "scripts", "src\dark_room_vault", "tests")) {
    $destSub = Join-Path $GitHubStaging $d
    New-Item -ItemType Directory -Force -Path $destSub | Out-Null
    Get-ChildItem ".\$d" -File | Where-Object { $_.Extension -ne ".pyc" } | Copy-Item -Destination $destSub -Force
}
Compress-Archive -Path "$GitHubStaging\*" -DestinationPath ".\dist\DarkRoomVault-Alpha2.0-github-source.zip" -Force

Write-Host "Done! Artifacts in .\dist:"
Get-ChildItem .\dist | Format-Table Name, Length -AutoSize
