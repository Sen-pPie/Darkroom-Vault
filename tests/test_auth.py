"""Tests for clean browser discovery and auth launch configuration."""

from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from dark_room_vault.auth import (
    PlaywrightAuthManager,
    find_system_browser_executable,
)
from dark_room_vault.models import AuthSession


def test_find_system_browser_executable_returns_existing_path_or_none() -> None:
    exe = find_system_browser_executable()
    if exe is not None:
        assert exe.exists()
        assert exe.name.lower() in {"chrome.exe", "msedge.exe", "google-chrome", "chromium", "microsoft-edge"}


def test_clean_browser_launch_omits_no_sandbox_and_enable_automation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched_cmds: list[list[str]] = []

    class DummyProc:
        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

    def fake_popen(cmd):
        launched_cmds.append(list(cmd))
        return DummyProc()

    monkeypatch.setattr("dark_room_vault.auth.subprocess.Popen", fake_popen)
    monkeypatch.setattr("dark_room_vault.auth._wait_for_cdp_endpoint", lambda port, proc, timeout_seconds=15.0: True)
    monkeypatch.setattr(
        "dark_room_vault.auth.find_system_browser_executable",
        lambda: Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    )

    expected = AuthSession(access_token="tok-123", api_key="key-123", catalog_id="cat-123")
    manager = PlaywrightAuthManager(app_dir=tmp_path)
    monkeypatch.setattr(
        manager,
        "_attach_cdp_and_capture",
        lambda **kwargs: expected,
    )

    ready = threading.Event()
    opened_called = []

    def on_opened() -> None:
        opened_called.append(True)
        ready.set()

    result = manager.capture_session(
        ready_to_capture_event=ready,
        browser_opened_callback=on_opened,
    )

    assert result == expected
    assert opened_called == [True]
    assert len(launched_cmds) == 1
    cmd = launched_cmds[0]
    assert "--no-sandbox" not in cmd
    assert "--enable-automation" not in cmd
    assert any(arg.startswith("--remote-debugging-port=") for arg in cmd)
    assert any(arg.startswith("--user-data-dir=") for arg in cmd)


def test_gui_has_two_step_signin_and_capture_buttons(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from dark_room_vault.gui import DarkRoomVaultWindow

    _ = QApplication.instance() or QApplication([])
    win = DarkRoomVaultWindow(settings_path=tmp_path / "settings.json")
    assert win.signin_btn.text() == "1. Sign In via Browser"
    assert win.capture_btn.text() == "2. Capture Session (After Login)"
    assert win.capture_btn.isEnabled() is False
    win.close()


def test_extract_from_page_storage_reads_adobe_ims_session_storage() -> None:
    captured = {
        "access_token": None,
        "api_key": None,
        "base_url": None,
        "catalog_id": None,
    }
    lock = threading.Lock()
    fake_page = MagicMock()
    fake_page.evaluate.return_value = {
        "key": "adobeid_ims_access_token/LightroomMobileWeb1/false/AdobeID,openid",
        "val": '{"tokenValue": "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.sampletokenvalue12345"}',
    }

    PlaywrightAuthManager._extract_from_page_storage(fake_page, captured, lock)

    assert captured["access_token"] == "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.sampletokenvalue12345"
    assert captured["api_key"] == "LightroomMobileWeb1"
    assert captured["base_url"] == "https://photos.adobe.io"


def test_extract_from_page_storage_prefers_unexpired_token_and_clear_session_removes_legacy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import time
    from dark_room_vault.auth import clear_session, load_session

    captured = {"access_token": None, "api_key": None, "base_url": None, "catalog_id": None}
    lock = threading.Lock()
    fake_page = MagicMock()
    future_ms = int((time.time() + 3600) * 1000)
    fake_page.evaluate.return_value = [
        {"key": "adobeid_ims_access_token/LightroomMobileWeb1/expired", "val": '{"tokenValue": "expired_token_should_be_skipped_0001", "expire": 1000}'},
        {"key": "adobeid_ims_access_token/LightroomMobileWeb1/fresh", "val": f'{{"tokenValue": "fresh_valid_token_value_should_win_0002", "expire": {future_ms}}}'},
    ]
    PlaywrightAuthManager._extract_from_page_storage(fake_page, captured, lock)
    assert captured["access_token"] == "fresh_valid_token_value_should_win_0002"

    # Legacy session fallback cleared by clear_session()
    local_app = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    legacy_dir = local_app / "LightroomOrganizer"
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "session.json").write_text('{"access_token": "old_tok", "api_key": "k"}', encoding="utf-8")
    assert load_session() is not None
    clear_session()
    assert load_session() is None
