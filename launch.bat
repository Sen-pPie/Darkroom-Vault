@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -m dark_room_vault.main
) else (
    ".venv\Scripts\python.exe" -m dark_room_vault.main
)
