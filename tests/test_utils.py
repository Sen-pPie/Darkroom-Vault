"""Unit tests for XSSI stripping, path sanitization, and RAW format detection."""

from dark_room_vault.utils import (
    is_raw_format,
    parse_lightroom_json,
    sanitize_filename,
    sanitize_path_component,
    strip_xssi_prefix,
)


def test_strip_xssi_prefix_handles_adobe_guards() -> None:
    assert strip_xssi_prefix('while (1) {}\n{"id": "123"}') == '{"id": "123"}'
    assert strip_xssi_prefix('  while(1); {"ok": true}') == '{"ok": true}'
    assert parse_lightroom_json('while (1) {}\n{"resources": [1, 2]}') == {
        "resources": [1, 2]
    }


def test_sanitize_path_component_windows_safe() -> None:
    assert sanitize_path_component('Trip: 2026 / "Japan"?*') == "Trip_ 2026 _ _Japan___"
    assert sanitize_path_component("CON") == "_CON"
    assert sanitize_path_component("...   ") == "Untitled"
    assert sanitize_path_component("Trailing.") == "Trailing"


def test_sanitize_filename_preserves_extension() -> None:
    assert sanitize_filename("DSC:001?.ARW") == "DSC_001_.ARW"
    assert sanitize_filename("", fallback_stem="photo", default_ext="cr3") == "photo.cr3"


def test_is_raw_format() -> None:
    assert is_raw_format("IMG_1234.CR3") is True
    assert is_raw_format("photo.nef") is True
    assert is_raw_format("frame", file_format="dng") is True
    assert is_raw_format("edit.jpg", file_format="jpg") is False
    assert is_raw_format("clip.ARW", media_type="video") is False
