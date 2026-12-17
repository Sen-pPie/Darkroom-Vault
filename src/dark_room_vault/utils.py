"""Utility helpers for JSON parsing, Windows path safety, and format detection."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

# Common camera RAW file extensions supported by Adobe Lightroom
RAW_EXTENSIONS: frozenset[str] = frozenset(
    {
        "3fr",
        "ari",
        "arw",
        "bay",
        "cr2",
        "cr3",
        "crw",
        "dcr",
        "dcs",
        "dng",
        "drf",
        "eip",
        "erf",
        "fff",
        "gpr",
        "iiq",
        "k25",
        "kdc",
        "mdc",
        "mef",
        "mos",
        "mrw",
        "nef",
        "nrw",
        "obm",
        "orf",
        "pef",
        "ptx",
        "pxn",
        "r3d",
        "raf",
        "raw",
        "rw2",
        "rwl",
        "rwz",
        "sr2",
        "srf",
        "srw",
        "x3f",
    }
)

_XSSI_PREFIX_RE = re.compile(r"^\s*while\s*\(\s*1\s*\)\s*(?:\{\s*\}|;)?\s*")
_WINDOWS_ILLEGAL_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def strip_xssi_prefix(text: str) -> str:
    """Remove Adobe's `while (1) {}` XSSI guard prefix from JSON text."""
    return _XSSI_PREFIX_RE.sub("", text, count=1).strip()


def parse_lightroom_json(text: str) -> Any:
    """Parse JSON returned by Lightroom APIs after stripping any XSSI prefix."""
    cleaned = strip_xssi_prefix(text)
    if not cleaned:
        return {}
    return json.loads(cleaned)


def sanitize_path_component(name: str, fallback: str = "Untitled", max_len: int = 120) -> str:
    """Sanitize a folder or file stem so it is safe on Windows and POSIX filesystems."""
    cleaned = _WINDOWS_ILLEGAL_CHARS_RE.sub("_", name or "").strip().rstrip(". ")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        cleaned = fallback
    stem_upper = cleaned.split(".")[0].upper()
    if stem_upper in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(". ")
    return cleaned or fallback


def sanitize_filename(filename: str, fallback_stem: str = "asset", default_ext: str = "") -> str:
    """Sanitize a full filename preserving its extension safely."""
    raw_name = (filename or "").strip()
    if not raw_name:
        ext = f".{default_ext.lstrip('.')}" if default_ext else ""
        return f"{sanitize_path_component(fallback_stem)}{ext}"
    p = Path(raw_name)
    stem = sanitize_path_component(p.stem, fallback=fallback_stem, max_len=110)
    suffix = _WINDOWS_ILLEGAL_CHARS_RE.sub("", p.suffix).strip()
    if not suffix and default_ext:
        suffix = f".{default_ext.lstrip('.')}"
    return f"{stem}{suffix}"


def is_raw_format(
    filename: str = "",
    file_format: str | None = None,
    media_type: str | None = None,
) -> bool:
    """Return True if the asset is a camera RAW photo."""
    if media_type and media_type.lower() == "video":
        return False
    fmt = (file_format or "").lower().lstrip(".")
    if fmt in RAW_EXTENSIONS:
        return True
    ext = Path(filename or "").suffix.lower().lstrip(".")
    return ext in RAW_EXTENSIONS


def format_bytes(num_bytes: int) -> str:
    """Human-readable byte formatter."""
    size = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{size:.1f} TB"


def estimate_original_fallback_bytes(is_raw: bool, media_type: str = "image") -> int:
    """Fallback original byte estimate when `importSource.fileSize` is missing."""
    if (media_type or "").lower() == "video":
        return 50 * 1024 * 1024
    return (25 * 1024 * 1024) if is_raw else (5 * 1024 * 1024)


def estimate_jpeg_edit_bytes(original_size: int | None) -> int:
    """Estimate edited JPEG rendition size from an asset's original size."""
    if original_size and original_size > 0:
        return max(600_000, min(4_000_000, int(original_size * 0.12)))
    return 1_500_000


def legacy_app_data_dir() -> Path:
    """Return the legacy per-user app data directory from earlier builds."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "LightroomOrganizer"
    return Path.home() / ".lightroom-organizer"


def default_app_data_dir() -> Path:
    """Return the per-user app data directory for storing browser profiles & session cache."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "DarkRoomVault"
    return Path.home() / ".dark-room-vault"


def load_ui_settings(path: Path | None = None) -> dict[str, Any]:
    """Load persisted GUI settings such as last destination path and speed limit."""
    target = path or (default_app_data_dir() / "settings.json")
    if not target.exists() and path is None:
        legacy = legacy_app_data_dir() / "settings.json"
        if legacy.exists():
            target = legacy
    if not target.exists():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_ui_settings(settings: dict[str, Any], path: Path | None = None) -> Path:
    """Persist GUI settings safely to disk."""
    target = path or (default_app_data_dir() / "settings.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    return target
