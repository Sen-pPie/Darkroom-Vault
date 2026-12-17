"""Interactive browser authentication and session capture for Lightroom Web."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

import httpx
from playwright.sync_api import Request, Response, sync_playwright

from .models import AuthSession
from .utils import default_app_data_dir, legacy_app_data_dir, parse_lightroom_json

LIGHTROOM_WEB_URL = "https://lightroom.adobe.com/"
_CATALOG_ID_IN_URL_RE = re.compile(r"/v2/catalogs/([a-f0-9-]{16,64})", re.IGNORECASE)
_DEFAULT_WEB_API_KEY = "LightroomMobileWeb1"


def session_file_path(app_dir: Path | None = None) -> Path:
    """Return the path to the saved session cache file."""
    base = app_dir or default_app_data_dir()
    return base / "session.json"


def browser_profile_dir(app_dir: Path | None = None) -> Path:
    """Return the persistent browser profile directory."""
    base = app_dir or default_app_data_dir()
    return base / "browser_profile"


def save_session(session: AuthSession, path: Path | None = None) -> Path:
    """Persist captured AuthSession metadata to disk."""
    target = path or session_file_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(session.to_dict(), indent=2), encoding="utf-8")
    return target


def load_session(path: Path | None = None) -> AuthSession | None:
    """Load saved AuthSession if present and structurally complete."""
    target = path or session_file_path()
    if not target.exists() and path is None:
        legacy = legacy_app_data_dir() / "session.json"
        if legacy.exists():
            target = legacy
    if not target.exists():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        session = AuthSession.from_dict(data)
        return session if session.is_complete() else None
    except Exception:
        return None


def clear_session(path: Path | None = None) -> None:
    """Remove saved AuthSession file (and legacy session cache if clearing default)."""
    target = path or session_file_path()
    if target.exists():
        target.unlink()
    if path is None:
        legacy = legacy_app_data_dir() / "session.json"
        if legacy.exists():
            legacy.unlink()


def find_system_browser_executable() -> Path | None:
    """Locate a standard desktop Chrome or Edge executable on the system."""
    candidates: list[Path] = []
    if os.name == "nt":
        program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        candidates.extend(
            [
                Path(program_files) / "Google" / "Chrome" / "Application" / "chrome.exe",
                Path(program_files_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
                Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe",
                Path(program_files_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                Path(program_files) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            ]
        )
    else:
        for exe in ("google-chrome", "chromium", "microsoft-edge"):
            found = shutil.which(exe)
            if found:
                candidates.append(Path(found))

    for path in candidates:
        if path and path.exists() and path.is_file():
            return path
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_cdp_endpoint(port: int, proc: subprocess.Popen, timeout_seconds: float = 15.0) -> bool:
    """Wait until Chrome's local CDP endpoint answers `/json/version`."""
    deadline = time.monotonic() + timeout_seconds
    url = f"http://127.0.0.1:{port}/json/version"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            resp = httpx.get(url, timeout=1.0)
            if resp.status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


class PlaywrightAuthManager:
    """Launches a clean desktop browser for Adobe sign-in and captures API headers."""

    def __init__(self, app_dir: Path | None = None) -> None:
        self.app_dir = app_dir or default_app_data_dir()

    def capture_session(
        self,
        timeout_seconds: int = 300,
        cancel_event: threading.Event | None = None,
        ready_to_capture_event: threading.Event | None = None,
        browser_opened_callback: Callable[[], None] | None = None,
        status_callback: Callable[[str], None] | None = None,
        verify_session: Callable[[AuthSession], AuthSession | None] | None = None,
    ) -> AuthSession:
        """Launch Chrome cleanly without automation flags, wait for user login, then capture session.

        Launching the real system Chrome/Edge without `--no-sandbox` or
        `--enable-automation` (and attaching CDP only *after* the user finishes
        signing in) avoids both Chrome's `--no-sandbox` warning banner and OAuth
        "This browser or app may not be secure" rejections.
        """

        def emit(msg: str) -> None:
            if status_callback:
                status_callback(msg)

        profile_dir = browser_profile_dir(self.app_dir)
        profile_dir.mkdir(parents=True, exist_ok=True)

        browser_exe = find_system_browser_executable()
        if browser_exe is not None:
            return self._capture_via_clean_system_browser(
                browser_exe=browser_exe,
                profile_dir=profile_dir,
                timeout_seconds=timeout_seconds,
                cancel_event=cancel_event,
                ready_to_capture_event=ready_to_capture_event,
                browser_opened_callback=browser_opened_callback,
                emit=emit,
                verify_session=verify_session,
            )

        return self._capture_via_playwright_fallback(
            profile_dir=profile_dir,
            timeout_seconds=timeout_seconds,
            cancel_event=cancel_event,
            browser_opened_callback=browser_opened_callback,
            emit=emit,
            verify_session=verify_session,
        )

    def _capture_via_clean_system_browser(
        self,
        *,
        browser_exe: Path,
        profile_dir: Path,
        timeout_seconds: int,
        cancel_event: threading.Event | None,
        ready_to_capture_event: threading.Event | None,
        browser_opened_callback: Callable[[], None] | None,
        emit: Callable[[str], None],
        verify_session: Callable[[AuthSession], AuthSession | None] | None,
    ) -> AuthSession:
        port = _pick_free_port()
        cmd = [
            str(browser_exe),
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--new-window",
            LIGHTROOM_WEB_URL,
        ]
        emit(f"Opening {browser_exe.name} cleanly (sandbox enabled, no automation flags)...")
        proc = subprocess.Popen(cmd)
        try:
            if not _wait_for_cdp_endpoint(port, proc, timeout_seconds=15.0):
                if proc.poll() is not None:
                    raise RuntimeError(
                        "The browser exited immediately — an older Dark Room Vault browser "
                        "window is likely still open using this profile. Close that browser window "
                        "and click 'Sign In via Browser' again."
                    )
                raise RuntimeError(
                    "Timed out waiting for Chrome's local debugging port to become ready."
                )

            if browser_opened_callback:
                browser_opened_callback()

            if ready_to_capture_event is not None:
                emit(
                    "Browser opened! Sign in to Adobe Lightroom (including Google/2FA if used). "
                    "Once your Lightroom photo library is visible, click 'Capture Session (After Login)'."
                )
                deadline = time.monotonic() + timeout_seconds
                while not ready_to_capture_event.is_set():
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("Sign-in was cancelled.")
                    if proc.poll() is not None:
                        raise RuntimeError("Browser window was closed before session capture.")
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Timed out waiting for you to complete sign-in.")
                    time.sleep(0.25)

            emit("Connecting to browser to capture Lightroom session headers...")
            return self._attach_cdp_and_capture(
                port=port,
                proc=proc,
                cancel_event=cancel_event,
                emit=emit,
                verify_session=verify_session,
            )
        finally:
            self._terminate_browser_process(proc)

    def _attach_cdp_and_capture(
        self,
        *,
        port: int,
        proc: subprocess.Popen,
        cancel_event: threading.Event | None,
        emit: Callable[[str], None],
        verify_session: Callable[[AuthSession], AuthSession | None] | None,
    ) -> AuthSession:
        captured, lock, on_request, on_response = self._make_network_sniffer()

        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            try:
                if not browser.contexts:
                    raise RuntimeError("No browser context found after connecting.")
                context = browser.contexts[0]
                context.on("request", on_request)
                context.on("response", on_response)

                # Pick the Lightroom tab or open one if user closed/navigated away
                lr_page = None
                for candidate_page in context.pages:
                    if "lightroom.adobe.com" in (candidate_page.url or "").lower():
                        lr_page = candidate_page
                        break
                if lr_page is None:
                    lr_page = context.pages[0] if context.pages else context.new_page()
                    lr_page.goto(LIGHTROOM_WEB_URL, wait_until="domcontentloaded")
                else:
                    # Fast path: extract active Adobe IMS token directly from sessionStorage
                    self._extract_from_page_storage(lr_page, captured, lock)
                    with lock:
                        has_creds = bool(captured["access_token"] and captured["api_key"])
                    if not has_creds:
                        emit("Refreshing Lightroom tab to read active catalog token...")
                        lr_page.reload(wait_until="domcontentloaded")

                def tick() -> None:
                    self._extract_from_page_storage(lr_page, captured, lock)
                    lr_page.wait_for_timeout(350)

                verified_session = self._wait_for_verified_session(
                    captured=captured,
                    lock=lock,
                    timeout_seconds=45,
                    cancel_event=cancel_event,
                    is_browser_closed=lambda: proc.poll() is not None,
                    wait_tick=tick,
                    emit=emit,
                    verify_session=verify_session,
                )
                save_session(verified_session, session_file_path(self.app_dir))
                emit("Lightroom session verified and saved.")
                return verified_session
            finally:
                try:
                    browser.close()
                except Exception:
                    pass

    def _capture_via_playwright_fallback(
        self,
        *,
        profile_dir: Path,
        timeout_seconds: int,
        cancel_event: threading.Event | None,
        browser_opened_callback: Callable[[], None] | None,
        emit: Callable[[str], None],
        verify_session: Callable[[AuthSession], AuthSession | None] | None,
    ) -> AuthSession:
        captured, lock, on_request, on_response = self._make_network_sniffer()

        emit("Launching browser window (sandbox enabled) for Adobe Lightroom sign-in...")
        with sync_playwright() as p:
            context = self._launch_browser_context(p, profile_dir)
            try:
                page = context.pages[0] if context.pages else context.new_page()
                context.on("request", on_request)
                context.on("response", on_response)

                if browser_opened_callback:
                    browser_opened_callback()

                emit("Navigating to lightroom.adobe.com — please sign in if prompted.")
                page.goto(LIGHTROOM_WEB_URL, wait_until="domcontentloaded")

                verified_session = self._wait_for_verified_session(
                    captured=captured,
                    lock=lock,
                    timeout_seconds=timeout_seconds,
                    cancel_event=cancel_event,
                    is_browser_closed=lambda: len(context.pages) == 0,
                    wait_tick=lambda: page.wait_for_timeout(400),
                    emit=emit,
                    verify_session=verify_session,
                )
                save_session(verified_session, session_file_path(self.app_dir))
                emit("Lightroom session verified and saved.")
                return verified_session
            finally:
                try:
                    context.close()
                except Exception:
                    pass

    @staticmethod
    def _extract_from_page_storage(
        page,
        captured: dict[str, str | None],
        lock: threading.Lock,
    ) -> None:
        """Read the freshest Adobe IMS access token from Lightroom Web's sessionStorage."""
        try:
            entries = page.evaluate(
                """() => {
                    const out = [];
                    try {
                        for (const k of Object.keys(sessionStorage)) {
                            if (k.startsWith('adobeid_ims_access_token/')) {
                                out.push({ key: k, val: sessionStorage.getItem(k) });
                            }
                        }
                    } catch (e) {}
                    return out;
                }"""
            )
        except Exception:
            return
        if isinstance(entries, dict):
            entries = [entries]
        if not isinstance(entries, list) or not entries:
            return

        now_ms = time.time() * 1000.0
        best_token: str | None = None
        best_client_id = _DEFAULT_WEB_API_KEY
        best_expire = -1.0

        for raw in entries:
            if not isinstance(raw, dict) or not raw.get("val"):
                continue
            val_str = str(raw["val"])
            token: str | None = None
            expire_ms = 0.0
            try:
                parsed_val = json.loads(val_str)
                if isinstance(parsed_val, dict):
                    tok = parsed_val.get("tokenValue") or parsed_val.get("access_token")
                    if isinstance(tok, str) and len(tok) > 20:
                        token = tok
                    exp_raw = parsed_val.get("expire") or parsed_val.get("expiresAt")
                    if isinstance(exp_raw, (int, float)):
                        expire_ms = float(exp_raw) * (1000.0 if exp_raw < 10_000_000_000 else 1.0)
            except Exception:
                if len(val_str) > 20:
                    token = val_str

            if not token:
                continue
            if expire_ms > 0.0 and expire_ms <= now_ms:
                continue

            client_id = _DEFAULT_WEB_API_KEY
            key_parts = str(raw.get("key") or "").split("/")
            if len(key_parts) >= 2 and key_parts[1]:
                client_id = key_parts[1]

            if best_token is None or expire_ms > best_expire:
                best_token = token
                best_client_id = client_id
                best_expire = expire_ms

        if not best_token:
            return

        with lock:
            captured["access_token"] = best_token
            if not captured["api_key"]:
                captured["api_key"] = best_client_id
            if not captured["base_url"]:
                captured["base_url"] = "https://photos.adobe.io"

    @staticmethod
    def _make_network_sniffer():
        captured: dict[str, str | None] = {
            "access_token": None,
            "api_key": None,
            "base_url": None,
            "catalog_id": None,
        }
        lock = threading.Lock()

        def on_request(request: Request) -> None:
            url = request.url
            parsed = urlparse(url)
            host = (parsed.hostname or "").lower()
            if not (host.endswith(".adobe.io") or host.endswith(".adobe.com") or host.endswith(".adobelogin.com")):
                return

            headers = {k.lower(): v for k, v in request.headers.items()}
            auth_header = headers.get("authorization", "")
            api_key = headers.get("x-api-key")
            if not api_key and parsed.query:
                q_keys = parse_qs(parsed.query).get("api_key") or parse_qs(parsed.query).get("client_id")
                if q_keys:
                    api_key = q_keys[0]

            with lock:
                if auth_header.lower().startswith("bearer "):
                    token = auth_header.split(" ", 1)[1].strip()
                    if len(token) > 20:
                        captured["access_token"] = token
                if api_key and (
                    host in {"photos.adobe.io", "lr.adobe.io"}
                    or "lightroom" in api_key.lower()
                ):
                    captured["api_key"] = api_key.strip()
                if "/v2/" in parsed.path and host in {"photos.adobe.io", "lr.adobe.io"}:
                    captured["base_url"] = f"{parsed.scheme}://{parsed.netloc}"
                match = _CATALOG_ID_IN_URL_RE.search(parsed.path)
                if match:
                    captured["catalog_id"] = match.group(1)

        def on_response(response: Response) -> None:
            url = response.url
            parsed = urlparse(url)
            if "/v2/catalogs" not in parsed.path or response.status != 200:
                return
            try:
                payload = parse_lightroom_json(response.text())
            except Exception:
                return

            with lock:
                if host := parsed.netloc:
                    if parsed.hostname and parsed.hostname.endswith("adobe.io"):
                        captured["base_url"] = f"{parsed.scheme}://{host}"
                if isinstance(payload, dict):
                    if isinstance(payload.get("id"), str):
                        captured["catalog_id"] = payload["id"]
                    elif isinstance(payload.get("resources"), list) and payload["resources"]:
                        first = payload["resources"][0]
                        if isinstance(first, dict) and isinstance(first.get("id"), str):
                            captured["catalog_id"] = first["id"]

        return captured, lock, on_request, on_response

    @staticmethod
    def _wait_for_verified_session(
        *,
        captured: dict[str, str | None],
        lock: threading.Lock,
        timeout_seconds: int,
        cancel_event: threading.Event | None,
        is_browser_closed: Callable[[], bool],
        wait_tick: Callable[[], None],
        emit: Callable[[str], None],
        verify_session: Callable[[AuthSession], AuthSession | None] | None,
    ) -> AuthSession:
        deadline = time.monotonic() + timeout_seconds
        last_verify_attempt = 0.0

        while time.monotonic() < deadline:
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("Sign-in was cancelled.")
            if is_browser_closed():
                raise RuntimeError("Browser window was closed before sign-in finished.")

            with lock:
                token = captured["access_token"]
                api_key = captured["api_key"]
                base_url = captured["base_url"] or "https://photos.adobe.io"
                catalog_id = captured["catalog_id"]

            if token and api_key:
                candidate = AuthSession(
                    access_token=token,
                    api_key=api_key,
                    base_url=base_url,
                    catalog_id=catalog_id,
                )
                now = time.monotonic()
                if verify_session and (now - last_verify_attempt) >= 2.0:
                    last_verify_attempt = now
                    emit("Session token detected — verifying Lightroom catalog access...")
                    verified = verify_session(candidate)
                    if verified is not None:
                        return verified
                elif not verify_session and catalog_id:
                    return candidate

            wait_tick()

        raise TimeoutError(
            "Could not capture a Lightroom session yet. Make sure you are signed in and "
            "your photos are visible on lightroom.adobe.com, then try again."
        )

    @staticmethod
    def _terminate_browser_process(proc: subprocess.Popen) -> None:
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=4)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    @staticmethod
    def _launch_browser_context(playwright_instance, profile_dir: Path):
        """Fallback launcher with sandbox enabled and automation flags suppressed."""
        launch_errors: list[str] = []
        for channel in ("chrome", "msedge", None):
            kwargs = {
                "user_data_dir": str(profile_dir),
                "headless": False,
                "chromium_sandbox": True,
                "ignore_default_args": ["--enable-automation"],
                "args": ["--disable-blink-features=AutomationControlled"],
                "viewport": {"width": 1280, "height": 840},
            }
            if channel is not None:
                kwargs["channel"] = channel
            try:
                return playwright_instance.chromium.launch_persistent_context(**kwargs)
            except Exception as exc:
                launch_errors.append(f"{channel or 'chromium'}: {exc}")
        raise RuntimeError(
            "Unable to launch a browser for Lightroom sign-in. "
            "Install Google Chrome/Edge or run `playwright install chromium`. "
            f"Details: {'; '.join(launch_errors)}"
        )
