"""Plain-language changelog entries from the initial build through Alpha 1.0."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ChangelogEntry:
    """Single milestone entry in the application changelog."""

    version: str
    title: str
    highlights: tuple[str, ...]


CHANGELOG_ENTRIES: tuple[ChangelogEntry, ...] = (
    ChangelogEntry(
        version="Alpha 2.0",
        title="Sync Reliability, Clean Cancellation & Full Settings Persistence",
        highlights=(
            "Fixed repeat Sync runs and Dry-Run Previews so already-downloaded files are always skipped accurately without creating manifest files during Dry Runs.",
            "Fixed Unsorted photo detection so photos in unchecked albums stay excluded from Unsorted_No_Album, and ensured Sign Out clears legacy cached sessions too.",
            "Improved Stop and Pause responsiveness across library loading, dry-run scans, retries, and long pauses with clean cancellation and safe settings recovery.",
            "Expanded saved preferences to remember your organization checkboxes and custom subfolder names alongside destination, speed limit, and worker count.",
            "Improved high-DPI and Windows magnification responsiveness with screen-aware sizing, a scrollable controls pane, word-wrapped header/status labels, and font-scaled animated widgets.",
        ),
    ),
    ChangelogEntry(
        version="Alpha 1.0",
        title="Dark Room Vault Standalone Windows Release & Changelog",
        highlights=(
            "Branded the application as Dark Room Vault (Alpha 1.0) with a custom fox application icon.",
            "Packaged standalone Windows executables (folder bundle, portable ZIP, and single-file .exe) that run without Python installed.",
            "Added the Made with love by Sen Yugen footer credit and this built-in Changelog viewer.",
        ),
    ),
    ChangelogEntry(
        version="Build 0.8",
        title="Fox Scouting Animation During Scans",
        highlights=(
            "Added a magnifying-glass scouting animation so the fox trots slowly back and forth while loading your library, measuring cloud size, or scanning albums before downloads start.",
        ),
    ),
    ChangelogEntry(
        version="Build 0.7",
        title="Animated 8-Worker Keyboard Desks",
        highlights=(
            "Expanded Parallel download workers from 1-6 up to 1-8 and saved your worker count across restarts.",
            "Added 8 animated desk stations beside the worker selector—active workers wake up and type on their keyboards while inactive or paused desks rest.",
        ),
    ),
    ChangelogEntry(
        version="Build 0.6",
        title="Live Bandwidth Limiter, Speed Reactions & Saved Destination",
        highlights=(
            "Added Max Download Speed (Mbps) controls (- Slow Down, custom Mbps box, + Speed Up, and live Mbps readout) to cap network usage on the fly.",
            "Added reactive drops onto the fox: raising the speed drops an energy drink and speeds up its stride, while lowering the speed drops a chill teacup and slows it down.",
            "Remembered your last chosen Local Drive / Storage destination and speed limit automatically between launches.",
        ),
    ),
    ChangelogEntry(
        version="Build 0.5",
        title="Animated Fox & Bookshelf Progress Scene",
        highlights=(
            "Added an animated fox next to the progress bar that runs to the cloud crate, grabs each completed RAW or JPEG file, files it onto a 3-shelf bookshelf, and moves on to the next item and album.",
        ),
    ),
    ChangelogEntry(
        version="Build 0.4",
        title="Photo Stack Expansion & 404 Download Fixes",
        highlights=(
            "Added link verification so edited photos with expired full-resolution links automatically fall back to crisp 2048px edited JPEGs instead of failing with 404.",
            "Added automatic expansion for Lightroom Photo Stacks so every individual photo inside a stack is downloaded cleanly.",
        ),
    ),
    ChangelogEntry(
        version="Build 0.3",
        title="Cloud Storage Sensing & Space Recommendations",
        highlights=(
            "Added automatic counting of your total cloud photos and videos plus an initial storage estimate as soon as your library loads.",
            "Added background exact-size scanning and a 10% safety buffer recommendation inside the destination panel, flagging when a drive needs more free space.",
        ),
    ),
    ChangelogEntry(
        version="Build 0.2",
        title="Clean Two-Step Browser Sign-In",
        highlights=(
            "Updated sign-in to open your regular Chrome or Edge browser without automation flags, eliminating --no-sandbox warnings and unsecure-browser login blocks.",
            "Added the two-step Sign In via Browser and Capture Session (After Login) flow for reliable Lightroom session capture.",
        ),
    ),
    ChangelogEntry(
        version="Build 0.1",
        title="Initial Foundation & Core Organizer",
        highlights=(
            "Built the desktop application to mirror your nested Lightroom Cloud folders and albums locally.",
            "Separated camera RAW originals, edited JPEGs, and non-RAW originals into dedicated subfolders inside each album.",
            "Added Preview Plan (Dry Run), Pause / Stop controls, and resumable local sync tracking so already-downloaded files are skipped automatically.",
        ),
    ),
)


def render_changelog_html() -> str:
    """Render the full changelog as styled HTML for the in-app viewer."""
    sections: list[str] = [
        "<div style='font-family: Segoe UI, Arial, sans-serif; color: #e2e8f0;'>",
        "<h2 style='margin: 0 0 4px 0; color: #f8fafc;'>Dark Room Vault</h2>",
        "<p style='margin: 0 0 14px 0; color: #94a3b8; font-size: 9.5pt;'>"
        "Complete update history from the initial build through Alpha 2.0.</p>",
    ]
    for entry in CHANGELOG_ENTRIES:
        items_html = "".join(
            f"<li style='margin-bottom: 4px; color: #cbd5e1;'>{item}</li>"
            for item in entry.highlights
        )
        sections.append(
            f"<div style='margin-bottom: 14px; padding: 10px 12px; background-color: #111317; "
            f"border: 1px solid #2d323b; border-radius: 6px;'>"
            f"<div style='font-weight: 700; color: #60a5fa; font-size: 10.5pt; margin-bottom: 4px;'>"
            f"{entry.version} &mdash; {entry.title}</div>"
            f"<ul style='margin: 4px 0 2px 18px; padding: 0;'>{items_html}</ul>"
            f"</div>"
        )
    sections.append("</div>")
    return "".join(sections)


def render_changelog_markdown() -> str:
    """Render the full changelog as Markdown."""
    lines = [
        "# Changelog — Dark Room Vault",
        "",
        "Complete update history from the initial build through **Alpha 2.0**.",
        "",
    ]
    for entry in CHANGELOG_ENTRIES:
        lines.append(f"## {entry.version} — {entry.title}")
        for item in entry.highlights:
            lines.append(f"- {item}")
        lines.append("")
    return "\n".join(lines)
