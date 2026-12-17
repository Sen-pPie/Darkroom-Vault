# Changelog — Dark Room Vault

Complete update history from the initial build through **Alpha 2.0**.

## Alpha 2.0 — Sync Reliability, Clean Cancellation & Full Settings Persistence
- Fixed repeat Sync runs and Dry-Run Previews so already-downloaded files are always skipped accurately without creating manifest files during Dry Runs.
- Fixed Unsorted photo detection so photos in unchecked albums stay excluded from `Unsorted_No_Album`, and ensured Sign Out clears legacy cached sessions too.
- Improved Stop and Pause responsiveness across library loading, dry-run scans, retries, and long pauses with clean cancellation and safe settings recovery.
- Expanded saved preferences to remember your organization checkboxes and custom subfolder names alongside destination, speed limit, and worker count.
- Improved high-DPI and Windows magnification responsiveness with screen-aware sizing, a scrollable controls pane, word-wrapped header/status labels, and font-scaled animated widgets.

## Alpha 1.0 — Dark Room Vault Standalone Windows Release & Changelog
- Branded the application as Dark Room Vault (Alpha 1.0) with a custom fox application icon.
- Packaged standalone Windows executables (folder bundle, portable ZIP, and single-file .exe) that run without Python installed.
- Added the Made with love by Sen Yugen footer credit and this built-in Changelog viewer.

## Build 0.8 — Fox Scouting Animation During Scans
- Added a magnifying-glass scouting animation so the fox trots slowly back and forth while loading your library, measuring cloud size, or scanning albums before downloads start.

## Build 0.7 — Animated 8-Worker Keyboard Desks
- Expanded Parallel download workers from 1-6 up to 1-8 and saved your worker count across restarts.
- Added 8 animated desk stations beside the worker selector—active workers wake up and type on their keyboards while inactive or paused desks rest.

## Build 0.6 — Live Bandwidth Limiter, Speed Reactions & Saved Destination
- Added Max Download Speed (Mbps) controls (- Slow Down, custom Mbps box, + Speed Up, and live Mbps readout) to cap network usage on the fly.
- Added reactive drops onto the fox: raising the speed drops an energy drink and speeds up its stride, while lowering the speed drops a chill teacup and slows it down.
- Remembered your last chosen Local Drive / Storage destination and speed limit automatically between launches.

## Build 0.5 — Animated Fox & Bookshelf Progress Scene
- Added an animated fox next to the progress bar that runs to the cloud crate, grabs each completed RAW or JPEG file, files it onto a 3-shelf bookshelf, and moves on to the next item and album.

## Build 0.4 — Photo Stack Expansion & 404 Download Fixes
- Added link verification so edited photos with expired full-resolution links automatically fall back to crisp 2048px edited JPEGs instead of failing with 404.
- Added automatic expansion for Lightroom Photo Stacks so every individual photo inside a stack is downloaded cleanly.

## Build 0.3 — Cloud Storage Sensing & Space Recommendations
- Added automatic counting of your total cloud photos and videos plus an initial storage estimate as soon as your library loads.
- Added background exact-size scanning and a 10% safety buffer recommendation inside the destination panel, flagging when a drive needs more free space.

## Build 0.2 — Clean Two-Step Browser Sign-In
- Updated sign-in to open your regular Chrome or Edge browser without automation flags, eliminating --no-sandbox warnings and unsecure-browser login blocks.
- Added the two-step Sign In via Browser and Capture Session (After Login) flow for reliable Lightroom session capture.

## Build 0.1 — Initial Foundation & Core Organizer
- Built the desktop application to mirror your nested Lightroom Cloud folders and albums locally.
- Separated camera RAW originals, edited JPEGs, and non-RAW originals into dedicated subfolders inside each album.
- Added Preview Plan (Dry Run), Pause / Stop controls, and resumable local sync tracking so already-downloaded files are skipped automatically.
