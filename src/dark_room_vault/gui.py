"""PySide6 desktop GUI for Dark Room Vault."""

from __future__ import annotations

import shutil
import sys
import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import RELEASE_LABEL
from .api_client import LightroomAuthExpiredError, LightroomClient
from .auth import PlaywrightAuthManager, clear_session, load_session, save_session
from .changelog import render_changelog_html
from .creature_widget import SyncCreatureWidget, WorkerDeskWidget
from .models import AlbumNode, AuthSession, StorageEstimate, SyncConfig, SyncPlan, SyncStats
from .rate_limiter import BandwidthLimiter
from .sync_engine import MANIFEST_FILENAME, ManifestStore, SyncRunner, build_sync_plan
from .tree_builder import build_album_tree
from .utils import format_bytes, load_ui_settings, save_ui_settings


_DARK_STYLESHEET = """
QMainWindow, QWidget {
    background-color: #181a1f;
    color: #e4e7ec;
    font-family: "Segoe UI", Arial, sans-serif;
    font-size: 10pt;
}
QGroupBox {
    border: 1px solid #2d323b;
    border-radius: 8px;
    margin-top: 12px;
    padding: 12px 10px 10px 10px;
    font-weight: 600;
    color: #c8d0dc;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
}
QLineEdit, QSpinBox, QPlainTextEdit, QTreeWidget {
    background-color: #111317;
    border: 1px solid #2e3440;
    border-radius: 6px;
    padding: 5px 8px;
    color: #e4e7ec;
    selection-background-color: #2f6fed;
}
QLineEdit:focus, QSpinBox:focus, QTreeWidget:focus {
    border-color: #4c8bf5;
}
QPushButton {
    background-color: #262b34;
    border: 1px solid #373e4b;
    border-radius: 6px;
    padding: 7px 14px;
    color: #e4e7ec;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #303744;
    border-color: #4b5567;
}
QPushButton:disabled {
    background-color: #1e2128;
    color: #6c7380;
    border-color: #262a33;
}
QPushButton#primaryBtn {
    background-color: #2563eb;
    border-color: #3b82f6;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#primaryBtn:hover {
    background-color: #1d4ed8;
}
QPushButton#primaryBtn:disabled {
    background-color: #1e3a6e;
    border-color: #264887;
    color: #8ea8d9;
}
QPushButton#successBtn {
    background-color: #15803d;
    border-color: #22c55e;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#successBtn:hover {
    background-color: #166534;
}
QPushButton#successBtn:disabled {
    background-color: #182a20;
    border-color: #233d2e;
    color: #6b8e78;
}
QPushButton#dangerBtn {
    background-color: #7f1d1d;
    border-color: #991b1b;
    color: #ffffff;
}
QPushButton#dangerBtn:hover {
    background-color: #991b1b;
}
QProgressBar {
    border: 1px solid #2e3440;
    border-radius: 6px;
    background-color: #111317;
    text-align: center;
    height: 22px;
    color: #f3f4f6;
}
QProgressBar::chunk {
    background-color: #2563eb;
    border-radius: 5px;
}
QTabWidget::pane {
    border: 1px solid #2d323b;
    border-radius: 6px;
    top: -1px;
}
QTabBar::tab {
    background: #20242c;
    border: 1px solid #2d323b;
    padding: 6px 14px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background: #111317;
    border-bottom-color: #111317;
    color: #ffffff;
    font-weight: 600;
}
QScrollArea {
    background: transparent;
    border: none;
}
"""


def _safe_int(value: object, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(float(value)) if value is not None and value != "" else default
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _safe_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"true", "1", "yes"}:
            return True
        if low in {"false", "0", "no"}:
            return False
    return default


def _safe_str(value: object, default: str) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return default


class AuthWorker(QObject):
    """Background worker for clean browser sign-in and CDP session capture."""

    status = Signal(str)
    browser_opened = Signal()
    finished_ok = Signal(object)
    cancelled = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        cancel_event: threading.Event,
        ready_to_capture_event: threading.Event,
    ) -> None:
        super().__init__()
        self.cancel_event = cancel_event
        self.ready_to_capture_event = ready_to_capture_event

    def run(self) -> None:
        try:
            manager = PlaywrightAuthManager()

            def verify(candidate: AuthSession) -> AuthSession | None:
                try:
                    with LightroomClient(
                        candidate, timeout=20.0, cancel_event=self.cancel_event
                    ) as client:
                        return client.verify_and_fill_catalog()
                except Exception:
                    return None

            session = manager.capture_session(
                timeout_seconds=300,
                cancel_event=self.cancel_event,
                ready_to_capture_event=self.ready_to_capture_event,
                browser_opened_callback=self.browser_opened.emit,
                status_callback=self.status.emit,
                verify_session=verify,
            )
            save_session(session)
            self.finished_ok.emit(session)
        except InterruptedError as exc:
            self.cancelled.emit(str(exc) or "Sign-in cancelled.")
        except Exception as exc:
            self.failed.emit(str(exc))


class LoadLibraryWorker(QObject):
    """Background worker to verify session, fetch folders/albums, and sample cloud size."""

    status = Signal(str)
    finished_ok = Signal(object, object, object, object)  # session, roots, nodes_by_id, estimate
    cancelled = Signal(str)
    auth_expired = Signal(str)
    failed = Signal(str)

    def __init__(self, session: AuthSession, cancel_event: threading.Event | None = None) -> None:
        super().__init__()
        self.session = session
        self.cancel_event = cancel_event

    def run(self) -> None:
        try:
            if self.cancel_event and self.cancel_event.is_set():
                raise InterruptedError("Library load cancelled.")
            self.status.emit("Connecting to Adobe Lightroom catalog...")
            with LightroomClient(self.session, cancel_event=self.cancel_event) as client:
                verified = client.verify_and_fill_catalog()
                save_session(verified)
                if self.cancel_event and self.cancel_event.is_set():
                    raise InterruptedError("Library load cancelled.")
                self.status.emit("Fetching Lightroom Folders and Albums...")
                nodes = client.list_albums(verified.catalog_id)
                roots, nodes_by_id = build_album_tree(nodes)
                self.status.emit("Reading cloud photo counts & sample sizes...")
                try:
                    estimate = client.estimate_catalog_storage(
                        verified.catalog_id,
                        sample_only=True,
                        cancel_event=self.cancel_event,
                    )
                except InterruptedError:
                    raise
                except Exception:
                    estimate = None
                self.finished_ok.emit(verified, roots, nodes_by_id, estimate)
        except InterruptedError as exc:
            self.cancelled.emit(str(exc) or "Library load cancelled.")
        except LightroomAuthExpiredError as exc:
            self.auth_expired.emit(str(exc))
        except Exception as exc:
            self.failed.emit(str(exc))


class CloudSizeWorker(QObject):
    """Background worker to compute exact total cloud storage across all assets."""

    progress = Signal(int, int)
    finished_ok = Signal(object)  # StorageEstimate
    failed = Signal(str)

    def __init__(self, session: AuthSession, cancel_event: threading.Event) -> None:
        super().__init__()
        self.session = session
        self.cancel_event = cancel_event

    def run(self) -> None:
        try:
            with LightroomClient(self.session, cancel_event=self.cancel_event) as client:
                estimate = client.estimate_catalog_storage(
                    self.session.catalog_id,
                    sample_only=False,
                    cancel_event=self.cancel_event,
                    progress_callback=lambda seen, total: self.progress.emit(seen, total),
                )
            self.finished_ok.emit(estimate)
        except InterruptedError:
            pass
        except Exception as exc:
            self.failed.emit(str(exc))


class PlanWorker(QObject):
    """Background worker to compute a dry-run SyncPlan."""

    status = Signal(str)
    finished_ok = Signal(object)
    cancelled = Signal(str)
    auth_expired = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        session: AuthSession,
        nodes_by_id: dict[str, AlbumNode],
        config: SyncConfig,
        cancel_event: threading.Event,
    ) -> None:
        super().__init__()
        self.session = session
        self.nodes_by_id = nodes_by_id
        self.config = config
        self.cancel_event = cancel_event

    def run(self) -> None:
        manifest: ManifestStore | None = None
        try:
            manifest_path = self.config.destination_dir / MANIFEST_FILENAME
            if manifest_path.exists():
                manifest = ManifestStore(manifest_path)
            with LightroomClient(self.session, cancel_event=self.cancel_event) as client:
                plan = build_sync_plan(
                    client,
                    self.nodes_by_id,
                    self.config,
                    manifest=manifest,
                    status_callback=self.status.emit,
                    cancel_event=self.cancel_event,
                )
            self.finished_ok.emit(plan)
        except InterruptedError as exc:
            self.cancelled.emit(str(exc) or "Plan preview cancelled.")
        except LightroomAuthExpiredError as exc:
            self.auth_expired.emit(str(exc))
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            if manifest is not None:
                manifest.close()


class SyncWorker(QObject):
    """Background worker that builds the plan (if needed) and executes downloads."""

    status = Signal(str)
    plan_ready = Signal(object)
    progress = Signal(object, str)  # SyncStats, message
    finished_ok = Signal(object)  # SyncStats
    cancelled = Signal(str)
    auth_expired = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        session: AuthSession,
        nodes_by_id: dict[str, AlbumNode],
        config: SyncConfig,
        pause_event: threading.Event,
        cancel_event: threading.Event,
        bandwidth_limiter: BandwidthLimiter | None = None,
        existing_plan: SyncPlan | None = None,
    ) -> None:
        super().__init__()
        self.session = session
        self.nodes_by_id = nodes_by_id
        self.config = config
        self.pause_event = pause_event
        self.cancel_event = cancel_event
        self.bandwidth_limiter = bandwidth_limiter
        self.existing_plan = existing_plan

    def run(self) -> None:
        manifest: ManifestStore | None = None
        try:
            self.config.destination_dir.mkdir(parents=True, exist_ok=True)
            manifest = ManifestStore(self.config.destination_dir / MANIFEST_FILENAME)

            plan = self.existing_plan
            if plan is None:
                self.status.emit("Building download & organization plan...")
                with LightroomClient(self.session, cancel_event=self.cancel_event) as client:
                    plan = build_sync_plan(
                        client,
                        self.nodes_by_id,
                        self.config,
                        manifest=manifest,
                        status_callback=self.status.emit,
                        cancel_event=self.cancel_event,
                    )
                self.plan_ready.emit(plan)

            runner = SyncRunner(self.session, self.config)
            stats = runner.run(
                plan,
                manifest=manifest,
                pause_event=self.pause_event,
                cancel_event=self.cancel_event,
                bandwidth_limiter=self.bandwidth_limiter,
                progress_callback=lambda s, m: self.progress.emit(s, m),
            )
            self.finished_ok.emit(stats)
        except InterruptedError as exc:
            self.cancelled.emit(str(exc) or "Sync cancelled.")
        except LightroomAuthExpiredError as exc:
            self.auth_expired.emit(str(exc))
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            if manifest is not None:
                manifest.close()


_SPEED_RUNGS = (1, 5, 10, 25, 50, 100, 200, 350, 500, 1000)


class DarkRoomVaultWindow(QMainWindow):
    """Main application window."""

    def __init__(self, settings_path: Path | None = None) -> None:
        super().__init__()
        self.setWindowTitle(f"Dark Room Vault ({RELEASE_LABEL})")
        self.setMinimumSize(640, 460)
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            target_w = min(1280, max(640, int(avail.width() * 0.92)))
            target_h = min(840, max(480, int(avail.height() * 0.92)))
            self.resize(target_w, target_h)
        else:
            self.resize(1240, 820)
        icon_path = _resolve_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))

        self._settings_path = settings_path
        self._saved_settings = load_ui_settings(self._settings_path)
        initial_mbps = _safe_int(self._saved_settings.get("max_download_mbps"), 0, 0, 5000)
        self._last_mbps_setting = initial_mbps

        self.session: AuthSession | None = load_session()
        self.roots: list[AlbumNode] = []
        self.nodes_by_id: dict[str, AlbumNode] = {}
        self.last_plan: SyncPlan | None = None
        self.cloud_estimate: StorageEstimate | None = None
        self._current_drive_free_bytes: int | None = None

        self._active_thread: QThread | None = None
        self._active_worker: QObject | None = None
        self._size_thread: QThread | None = None
        self._size_worker: QObject | None = None
        self._size_cancel_event = threading.Event()
        self._pause_event = threading.Event()
        self._cancel_event = threading.Event()
        self._ready_to_capture_event = threading.Event()
        self._bandwidth_limiter = BandwidthLimiter(float(self._last_mbps_setting))

        self._speed_poll_timer = QTimer(self)
        self._speed_poll_timer.setInterval(500)
        self._speed_poll_timer.timeout.connect(self._refresh_live_speed)

        self._build_ui()
        self.creature_widget.set_speed_limit_mbps(float(self._last_mbps_setting))
        self._refresh_connection_badge()
        self._update_disk_space()
        self._update_path_example()

        if self.session is not None:
            self._append_log("Found saved Lightroom session. Click 'Load Library' to sync albums.")

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(14, 12, 14, 12)
        root_layout.setSpacing(10)

        # Header bar (2-row responsive controls so scaling never overflows horizontally)
        header = QHBoxLayout()
        header.setSpacing(12)
        title_box = QVBoxLayout()
        title_lbl = QLabel("Dark Room Vault")
        title_font = QFont()
        title_font.setPointSize(15)
        title_font.setBold(True)
        title_lbl.setFont(title_font)
        subtitle_lbl = QLabel(
            "Sign in via browser, mirror your Lightroom folders & albums, and split RAW originals from edited JPEGs onto your local drive or SSD."
        )
        subtitle_lbl.setWordWrap(True)
        subtitle_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        subtitle_lbl.setStyleSheet("color: #9aa4b2; font-size: 9.5pt;")
        title_box.addWidget(title_lbl)
        title_box.addWidget(subtitle_lbl)
        header.addLayout(title_box, stretch=1)

        header_controls = QVBoxLayout()
        header_controls.setSpacing(6)

        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        status_row.addStretch()

        self.status_badge = QLabel("Not Connected")
        self.status_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_badge.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.status_badge.setStyleSheet(
            "background-color: #2b2226; color: #f87171; border: 1px solid #5c2d35; border-radius: 14px; padding: 5px 12px; font-weight: 600;"
        )
        status_row.addWidget(self.status_badge)

        self.load_lib_btn = QPushButton("Load Library")
        self.load_lib_btn.clicked.connect(self._on_load_library)
        status_row.addWidget(self.load_lib_btn)

        self.signout_btn = QPushButton("Sign Out")
        self.signout_btn.clicked.connect(self._on_sign_out)
        status_row.addWidget(self.signout_btn)
        header_controls.addLayout(status_row)

        auth_row = QHBoxLayout()
        auth_row.setSpacing(8)
        auth_row.addStretch()

        self.signin_btn = QPushButton("1. Sign In via Browser")
        self.signin_btn.setObjectName("primaryBtn")
        self.signin_btn.clicked.connect(self._on_sign_in)
        auth_row.addWidget(self.signin_btn)

        self.capture_btn = QPushButton("2. Capture Session (After Login)")
        self.capture_btn.setObjectName("successBtn")
        self.capture_btn.setEnabled(False)
        self.capture_btn.setToolTip(
            "Click after you finish signing in and your Lightroom photos appear in Chrome."
        )
        self.capture_btn.clicked.connect(self._on_capture_session_ready)
        auth_row.addWidget(self.capture_btn)
        header_controls.addLayout(auth_row)

        header.addLayout(header_controls)

        root_layout.addLayout(header)

        # Main splitter
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        root_layout.addWidget(splitter, stretch=1)

        # Left pane: Folder & Album tree
        left_group = QGroupBox("1. Lightroom Folders & Albums")
        left_group.setMinimumWidth(240)
        left_layout = QVBoxLayout(left_group)

        filter_row = QHBoxLayout()
        self.tree_filter = QLineEdit()
        self.tree_filter.setPlaceholderText("Filter folders or albums...")
        self.tree_filter.textChanged.connect(self._apply_tree_filter)
        filter_row.addWidget(self.tree_filter)
        left_layout.addLayout(filter_row)

        tree_btns = QGridLayout()
        tree_btns.setSpacing(6)
        self.select_all_btn = QPushButton("Select All")
        self.select_all_btn.clicked.connect(lambda: self._set_all_checked(True))
        self.deselect_all_btn = QPushButton("Clear")
        self.deselect_all_btn.clicked.connect(lambda: self._set_all_checked(False))
        self.expand_btn = QPushButton("Expand")
        self.collapse_btn = QPushButton("Collapse")
        tree_btns.addWidget(self.select_all_btn, 0, 0)
        tree_btns.addWidget(self.deselect_all_btn, 0, 1)
        tree_btns.addWidget(self.expand_btn, 1, 0)
        tree_btns.addWidget(self.collapse_btn, 1, 1)
        left_layout.addLayout(tree_btns)

        self.album_tree = QTreeWidget()
        self.album_tree.setHeaderLabels(["Folder / Album", "Type"])
        self.album_tree.setMinimumHeight(140)
        tree_header = self.album_tree.header()
        tree_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        tree_header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.album_tree.itemChanged.connect(self._invalidate_plan)
        self.expand_btn.clicked.connect(self.album_tree.expandAll)
        self.collapse_btn.clicked.connect(self.album_tree.collapseAll)
        left_layout.addWidget(self.album_tree, stretch=1)

        self.include_unsorted_chk = QCheckBox("Include Unsorted photos (no album)")
        self.include_unsorted_chk.setToolTip(
            "Also download cloud photos that are not assigned to any album."
        )
        self.include_unsorted_chk.setChecked(
            _safe_bool(self._saved_settings.get("include_unsorted"), False)
        )
        self.include_unsorted_chk.toggled.connect(self._on_settings_changed)
        left_layout.addWidget(self.include_unsorted_chk)

        splitter.addWidget(left_group)

        # Right pane: Destination, settings, progress, logs
        right_container = QWidget()
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(0, 0, 6, 0)
        right_layout.setSpacing(8)

        # Destination card
        dest_group = QGroupBox("2. Local Drive / SSD Destination")
        dest_layout = QVBoxLayout(dest_group)
        dest_row = QHBoxLayout()
        default_dest = str(
            self._saved_settings.get("destination_dir")
            or (Path.home() / "Pictures" / "Lightroom_Backup")
        )
        self.dest_edit = QLineEdit(default_dest)
        self.dest_edit.textChanged.connect(self._on_dest_changed)
        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self._on_browse_dest)
        dest_row.addWidget(self.dest_edit, stretch=1)
        dest_row.addWidget(browse_btn)
        dest_layout.addLayout(dest_row)

        self.disk_space_lbl = QLabel("Free space: --")
        self.disk_space_lbl.setStyleSheet("color: #9aa4b2; font-size: 9pt;")
        dest_layout.addWidget(self.disk_space_lbl)

        rec_row = QHBoxLayout()
        self.storage_rec_lbl = QLabel(
            "Recommended SSD space: Load Library to sense your cloud photos & storage size."
        )
        self.storage_rec_lbl.setWordWrap(True)
        self.storage_rec_lbl.setStyleSheet("color: #93c5fd; font-size: 9pt;")
        self.scan_size_btn = QPushButton("Measure Exact Size")
        self.scan_size_btn.setEnabled(False)
        self.scan_size_btn.clicked.connect(self._on_scan_cloud_size)
        rec_row.addWidget(self.storage_rec_lbl, stretch=1)
        rec_row.addWidget(self.scan_size_btn)
        dest_layout.addLayout(rec_row)
        right_layout.addWidget(dest_group)

        # Organization & format settings
        opts_group = QGroupBox("3. Subcategories & File Organization")
        opts_form = QFormLayout(opts_group)
        opts_form.setSpacing(8)

        raw_row = QHBoxLayout()
        self.dl_originals_chk = QCheckBox("Download Original RAW files into subfolder:")
        self.dl_originals_chk.setChecked(
            _safe_bool(self._saved_settings.get("download_originals"), True)
        )
        self.dl_originals_chk.toggled.connect(self._on_settings_changed)
        self.raw_dir_edit = QLineEdit(
            _safe_str(self._saved_settings.get("raw_subfolder_name"), "RAW")
        )
        edit_w = max(180, QFontMetrics(QApplication.font()).horizontalAdvance("Originals_NonRAW") + 60)
        self.raw_dir_edit.setMinimumWidth(120)
        self.raw_dir_edit.setMaximumWidth(edit_w)
        self.raw_dir_edit.textChanged.connect(self._on_settings_changed)
        raw_row.addWidget(self.dl_originals_chk)
        raw_row.addStretch()
        raw_row.addWidget(self.raw_dir_edit)
        opts_form.addRow(raw_row)

        jpeg_row = QHBoxLayout()
        self.dl_jpegs_chk = QCheckBox("Download Edited JPEGs into subfolder:")
        self.dl_jpegs_chk.setChecked(
            _safe_bool(self._saved_settings.get("download_jpeg_edits"), True)
        )
        self.dl_jpegs_chk.toggled.connect(self._on_settings_changed)
        self.jpeg_dir_edit = QLineEdit(
            _safe_str(self._saved_settings.get("jpeg_edits_subfolder_name"), "JPEG_Edits")
        )
        self.jpeg_dir_edit.setMinimumWidth(120)
        self.jpeg_dir_edit.setMaximumWidth(edit_w)
        self.jpeg_dir_edit.textChanged.connect(self._on_settings_changed)
        jpeg_row.addWidget(self.dl_jpegs_chk)
        jpeg_row.addStretch()
        jpeg_row.addWidget(self.jpeg_dir_edit)
        opts_form.addRow(jpeg_row)

        other_row = QHBoxLayout()
        other_lbl = QLabel("Non-RAW originals (JPG/HEIC/Video) subfolder:")
        self.other_dir_edit = QLineEdit(
            _safe_str(self._saved_settings.get("other_originals_subfolder_name"), "Originals_NonRAW")
        )
        self.other_dir_edit.setMinimumWidth(120)
        self.other_dir_edit.setMaximumWidth(edit_w)
        self.other_dir_edit.setCursorPosition(0)
        self.other_dir_edit.textChanged.connect(self._on_settings_changed)
        other_row.addWidget(other_lbl)
        other_row.addStretch()
        other_row.addWidget(self.other_dir_edit)
        opts_form.addRow(other_row)

        flags_grid = QGridLayout()
        flags_grid.setHorizontalSpacing(14)
        flags_grid.setVerticalSpacing(4)
        self.fullsize_chk = QCheckBox("Request full-res edited JPEGs (auto-fallback to 2560/2048px)")
        self.fullsize_chk.setChecked(
            _safe_bool(self._saved_settings.get("request_fullsize_generation"), True)
        )
        self.fullsize_chk.toggled.connect(self._on_settings_changed)
        self.skip_existing_chk = QCheckBox("Resume / skip existing")
        self.skip_existing_chk.setChecked(
            _safe_bool(self._saved_settings.get("skip_existing"), True)
        )
        self.skip_existing_chk.toggled.connect(self._on_settings_changed)
        self.metadata_chk = QCheckBox("Save JSON metadata")
        self.metadata_chk.setChecked(
            _safe_bool(self._saved_settings.get("save_metadata_json"), False)
        )
        self.metadata_chk.toggled.connect(self._on_settings_changed)
        flags_grid.addWidget(self.fullsize_chk, 0, 0, 1, 2)
        flags_grid.addWidget(self.skip_existing_chk, 1, 0)
        flags_grid.addWidget(self.metadata_chk, 1, 1)
        flags_grid.setColumnStretch(2, 1)
        opts_form.addRow(flags_grid)

        workers_row = QHBoxLayout()
        workers_lbl = QLabel("Parallel download workers:")
        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, 8)
        initial_workers = _safe_int(self._saved_settings.get("max_workers"), 3, 1, 8)
        self.workers_spin.setValue(initial_workers)
        self.workers_spin.setMinimumWidth(
            max(56, self.workers_spin.fontMetrics().horizontalAdvance("88") + 36)
        )
        self.worker_desk_widget = WorkerDeskWidget(
            max_workers=8,
            active_workers=initial_workers,
        )
        self.workers_spin.valueChanged.connect(self._on_workers_changed)
        workers_row.addWidget(workers_lbl)
        workers_row.addWidget(self.workers_spin)
        workers_row.addWidget(self.worker_desk_widget, stretch=1)
        opts_form.addRow(workers_row)

        self.path_preview_lbl = QLabel()
        self.path_preview_lbl.setWordWrap(True)
        self.path_preview_lbl.setStyleSheet("color: #7dd3fc; font-size: 9pt; padding-top: 2px;")
        opts_form.addRow("Target layout:", self.path_preview_lbl)

        right_layout.addWidget(opts_group)

        # Controls & Progress
        sync_group = QGroupBox("4. Preview & Sync")
        sync_layout = QVBoxLayout(sync_group)

        btn_row = QHBoxLayout()
        self.preview_btn = QPushButton("Preview Plan (Dry Run)")
        self.preview_btn.clicked.connect(self._on_preview_plan)
        self.start_btn = QPushButton("Start Download & Organize")
        self.start_btn.setObjectName("primaryBtn")
        self.start_btn.clicked.connect(self._on_start_sync)
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self._on_toggle_pause)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setObjectName("dangerBtn")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._on_stop)
        btn_row.addWidget(self.preview_btn)
        btn_row.addWidget(self.start_btn)
        btn_row.addWidget(self.pause_btn)
        btn_row.addWidget(self.stop_btn)
        sync_layout.addLayout(btn_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        sync_layout.addWidget(self.progress_bar)

        self.creature_widget = SyncCreatureWidget()
        sync_layout.addWidget(self.creature_widget)

        speed_row = QHBoxLayout()
        speed_lbl = QLabel("Max Download Speed:")
        self.slow_down_btn = QPushButton("− Slow Down")
        self.slow_down_btn.setToolTip("Lower max network speed (drops a chill teacup)")
        self.slow_down_btn.clicked.connect(self._on_slow_down_speed)

        self.speed_spin = QSpinBox()
        self.speed_spin.setRange(0, 5000)
        self.speed_spin.setSingleStep(10)
        self.speed_spin.setKeyboardTracking(False)
        self.speed_spin.setSpecialValueText("Unlimited")
        self.speed_spin.setSuffix(" Mbps")
        self.speed_spin.setMinimumWidth(
            max(115, self.speed_spin.fontMetrics().horizontalAdvance("Unlimited Mbps") + 32)
        )
        self.speed_spin.setValue(self._last_mbps_setting)
        self.speed_spin.valueChanged.connect(self._on_speed_spin_changed)

        self.speed_up_btn = QPushButton("+ Speed Up")
        self.speed_up_btn.setToolTip("Raise max network speed (drops an energy drink)")
        self.speed_up_btn.clicked.connect(self._on_speed_up_speed)

        self.live_speed_lbl = QLabel("Live: idle")
        self.live_speed_lbl.setStyleSheet("color: #9aa4b2; font-size: 9pt;")

        speed_row.addWidget(speed_lbl)
        speed_row.addWidget(self.slow_down_btn)
        speed_row.addWidget(self.speed_spin)
        speed_row.addWidget(self.speed_up_btn)
        speed_row.addStretch()
        speed_row.addWidget(self.live_speed_lbl)
        sync_layout.addLayout(speed_row)

        self.stats_lbl = QLabel("Ready.")
        self.stats_lbl.setWordWrap(True)
        self.stats_lbl.setStyleSheet("color: #cbd5e1; font-size: 9.5pt;")
        sync_layout.addWidget(self.stats_lbl)
        right_layout.addWidget(sync_group)

        # Output Tabs
        self.output_tabs = QTabWidget()
        self.output_tabs.setMinimumHeight(140)
        self.plan_text = QPlainTextEdit()
        self.plan_text.setReadOnly(True)
        self.plan_text.setPlaceholderText(
            "Click 'Preview Plan (Dry Run)' to inspect your exact local folder structure and file counts before downloading."
        )
        self.log_text = QPlainTextEdit()
        self.log_text.setReadOnly(True)
        self.output_tabs.addTab(self.plan_text, "Plan Preview")
        self.output_tabs.addTab(self.log_text, "Activity Log")
        right_layout.addWidget(self.output_tabs, stretch=1)

        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_scroll.setWidget(right_container)
        right_scroll.setMinimumWidth(380)
        splitter.addWidget(right_scroll)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)
        total_w = max(800, self.width())
        splitter.setSizes([int(total_w * 0.34), int(total_w * 0.66)])

        footer_row = QHBoxLayout()
        version_lbl = QLabel(f"Dark Room Vault ({RELEASE_LABEL})")
        version_lbl.setStyleSheet("color: #64748b; font-size: 8.5pt;")
        self.footer_lbl = QLabel("Made with love by Sen Yugen")
        self.footer_lbl.setStyleSheet("color: #94a3b8; font-size: 8.5pt;")
        self.changelog_btn = QPushButton("Changelog")
        self.changelog_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.changelog_btn.setStyleSheet(
            "QPushButton { padding: 2px 10px; font-size: 8.5pt; color: #7dd3fc; background-color: #20242c; border: 1px solid #334155; border-radius: 5px; } "
            "QPushButton:hover { background-color: #2b323d; border-color: #60a5fa; }"
        )
        self.changelog_btn.clicked.connect(self._on_show_changelog)
        footer_row.addWidget(version_lbl)
        footer_row.addStretch()
        footer_row.addWidget(self.footer_lbl)
        footer_row.addWidget(self.changelog_btn)
        root_layout.addLayout(footer_row)

    def _build_changelog_dialog(self) -> QDialog:
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Changelog — Dark Room Vault ({RELEASE_LABEL})")
        dlg.resize(680, 560)
        layout = QVBoxLayout(dlg)
        browser = QTextBrowser(dlg)
        browser.setHtml(render_changelog_html())
        browser.setStyleSheet(
            "background-color: #181a1f; border: 1px solid #2d323b; border-radius: 6px; padding: 10px;"
        )
        layout.addWidget(browser, stretch=1)
        close_row = QHBoxLayout()
        close_row.addStretch()
        close_btn = QPushButton("Close", dlg)
        close_btn.clicked.connect(dlg.accept)
        close_row.addWidget(close_btn)
        layout.addLayout(close_row)
        return dlg

    def _on_show_changelog(self) -> None:
        dlg = self._build_changelog_dialog()
        dlg.exec()

    # ---- Helpers ----

    def _append_log(self, msg: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_text.appendPlainText(f"[{stamp}] {msg}")

    def _refresh_connection_badge(self) -> None:
        if self.session and self.session.is_complete():
            cid = self.session.catalog_id or "pending catalog"
            short_cid = cid[:12] + "..." if len(cid) > 15 else cid
            self.status_badge.setText(f"Connected ({short_cid})")
            self.status_badge.setStyleSheet(
                "background-color: #162e24; color: #4ade80; border: 1px solid #255c42; border-radius: 14px; padding: 5px 12px; font-weight: 600;"
            )
            self.load_lib_btn.setEnabled(True)
            self.signout_btn.setEnabled(True)
        else:
            self.status_badge.setText("Not Connected")
            self.status_badge.setStyleSheet(
                "background-color: #2b2226; color: #f87171; border: 1px solid #5c2d35; border-radius: 14px; padding: 5px 12px; font-weight: 600;"
            )
            self.load_lib_btn.setEnabled(False)
            self.signout_btn.setEnabled(False)

    def _set_busy(self, busy: bool, *, syncing: bool = False) -> None:
        self.signin_btn.setEnabled(not busy)
        self.load_lib_btn.setEnabled((not busy) and bool(self.session and self.session.is_complete()))
        self.signout_btn.setEnabled((not busy) and bool(self.session and self.session.is_complete()))
        self.preview_btn.setEnabled(not busy)
        self.start_btn.setEnabled(not busy)
        self.pause_btn.setEnabled(busy and syncing)
        self.stop_btn.setEnabled(busy)

    def _invalidate_plan(self) -> None:
        self.last_plan = None
        self._update_storage_recommendation()

    def _on_settings_changed(self) -> None:
        self._invalidate_plan()
        self._update_path_example()
        self._persist_ui_settings()

    def _on_dest_changed(self) -> None:
        self._invalidate_plan()
        self._update_disk_space()
        self._update_path_example()
        self._persist_ui_settings()

    def _persist_ui_settings(self) -> None:
        dest = self.dest_edit.text().strip()
        if dest:
            self._saved_settings["destination_dir"] = dest
        self._saved_settings["max_download_mbps"] = self.speed_spin.value()
        self._saved_settings["max_workers"] = self.workers_spin.value()
        self._saved_settings["include_unsorted"] = self.include_unsorted_chk.isChecked()
        self._saved_settings["download_originals"] = self.dl_originals_chk.isChecked()
        self._saved_settings["download_jpeg_edits"] = self.dl_jpegs_chk.isChecked()
        self._saved_settings["raw_subfolder_name"] = self.raw_dir_edit.text().strip() or "RAW"
        self._saved_settings["jpeg_edits_subfolder_name"] = (
            self.jpeg_dir_edit.text().strip() or "JPEG_Edits"
        )
        self._saved_settings["other_originals_subfolder_name"] = (
            self.other_dir_edit.text().strip() or "Originals_NonRAW"
        )
        self._saved_settings["request_fullsize_generation"] = self.fullsize_chk.isChecked()
        self._saved_settings["skip_existing"] = self.skip_existing_chk.isChecked()
        self._saved_settings["save_metadata_json"] = self.metadata_chk.isChecked()
        try:
            save_ui_settings(self._saved_settings, self._settings_path)
        except Exception:
            pass

    def _on_workers_changed(self, count: int) -> None:
        self.worker_desk_widget.set_active_workers(count)
        self._persist_ui_settings()

    def _on_slow_down_speed(self) -> None:
        curr = self.speed_spin.value()
        if curr == 0:
            new_val = 100
        elif curr <= 1:
            new_val = 1
        else:
            smaller = [r for r in _SPEED_RUNGS if r < curr]
            new_val = smaller[-1] if smaller else max(1, curr - 5)
        if new_val == curr and curr == 1:
            # Already at minimum 1 Mbps; still give visual chill feedback
            self.creature_widget.trigger_speed_chill(float(new_val))
            return
        self.speed_spin.setValue(new_val)

    def _on_speed_up_speed(self) -> None:
        curr = self.speed_spin.value()
        if curr == 0:
            # Already Unlimited; give energy boost visual feedback
            self.creature_widget.trigger_speed_boost(0.0)
            return
        larger = [r for r in _SPEED_RUNGS if r > curr]
        new_val = larger[0] if larger else 0
        self.speed_spin.setValue(new_val)

    def _on_speed_spin_changed(self, new_val: int) -> None:
        prev = self._last_mbps_setting
        self._last_mbps_setting = new_val
        self._bandwidth_limiter.set_limit_mbps(float(new_val))
        self._persist_ui_settings()

        got_faster = (prev > 0 and (new_val == 0 or new_val > prev))
        got_slower = (prev == 0 and new_val > 0) or (prev > 0 and 0 < new_val < prev)
        if got_faster:
            self.creature_widget.trigger_speed_boost(float(new_val))
        elif got_slower:
            self.creature_widget.trigger_speed_chill(float(new_val))
        else:
            self.creature_widget.set_speed_limit_mbps(float(new_val))

    def _refresh_live_speed(self) -> None:
        mbps = self._bandwidth_limiter.current_mbps()
        cap = self.speed_spin.value()
        cap_str = "Unlimited" if cap == 0 else f"{cap} Mbps cap"
        self.live_speed_lbl.setText(f"Live: {mbps:.1f} Mbps ({cap_str})")

    def _update_disk_space(self) -> None:
        raw_path = self.dest_edit.text().strip()
        if not raw_path:
            self._current_drive_free_bytes = None
            self.disk_space_lbl.setText("Free space: --")
            self._update_storage_recommendation()
            return
        probe = Path(raw_path)
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        try:
            usage = shutil.disk_usage(probe)
            self._current_drive_free_bytes = usage.free
            self.disk_space_lbl.setText(
                f"Free space on {probe}: {format_bytes(usage.free)} free of {format_bytes(usage.total)}"
            )
        except OSError:
            self._current_drive_free_bytes = None
            self.disk_space_lbl.setText("Free space: Drive not currently accessible")
        self._update_storage_recommendation()

    def _update_storage_recommendation(self) -> None:
        inc_orig = self.dl_originals_chk.isChecked()
        inc_jpeg = self.dl_jpegs_chk.isChecked()

        if self.last_plan is not None:
            rec_bytes = self.last_plan.recommended_free_bytes
            orig_bytes = self.last_plan.pending_originals_bytes
            jpeg_bytes = self.last_plan.pending_estimated_jpegs_bytes
            pending_cnt = len(self.last_plan.tasks) - self.last_plan.already_synced_count
            header = (
                f"Selected download ({pending_cnt} pending file(s)): "
                f"{format_bytes(orig_bytes)} originals + ~{format_bytes(jpeg_bytes)} est. JPEGs"
            )
            if self.cloud_estimate is not None:
                header += (
                    f"  |  Full cloud: {self.cloud_estimate.total_items:,} items"
                )
        elif self.cloud_estimate is not None:
            est = self.cloud_estimate
            rec_bytes = est.recommended_bytes(
                include_originals=inc_orig,
                include_jpegs=inc_jpeg,
            )
            tag = "Exact" if est.is_exact else "Est."
            parts = []
            if inc_orig:
                parts.append(f"{format_bytes(est.originals_bytes)} originals")
            if inc_jpeg:
                parts.append(f"~{format_bytes(est.estimated_jpegs_bytes)} est. JPEGs")
            breakdown = " + ".join(parts) if parts else "0 B"
            header = (
                f"Full Cloud Library ({tag}): {est.total_items:,} total "
                f"({est.image_count:,} photos, {est.video_count:,} videos) — {breakdown}"
            )
        else:
            self.storage_rec_lbl.setStyleSheet("color: #93c5fd; font-size: 9pt;")
            self.storage_rec_lbl.setText(
                "Recommended SSD space: Load Library to sense your cloud photos & storage size."
            )
            return

        if rec_bytes <= 0:
            self.storage_rec_lbl.setStyleSheet("color: #4ade80; font-size: 9pt;")
            self.storage_rec_lbl.setText(f"{header}\nRecommended free space: 0 B (nothing pending)")
            return

        free = self._current_drive_free_bytes
        if free is None:
            self.storage_rec_lbl.setStyleSheet("color: #93c5fd; font-size: 9pt;")
            self.storage_rec_lbl.setText(
                f"{header}\nRecommended SSD free space (with 10% buffer): {format_bytes(rec_bytes)}"
            )
        elif free >= rec_bytes:
            self.storage_rec_lbl.setStyleSheet("color: #4ade80; font-size: 9pt;")
            self.storage_rec_lbl.setText(
                f"{header}\nRecommended SSD free space (with 10% buffer): {format_bytes(rec_bytes)} — ✓ Enough free space on destination"
            )
        else:
            shortfall = rec_bytes - free
            self.storage_rec_lbl.setStyleSheet("color: #f87171; font-size: 9pt; font-weight: 600;")
            self.storage_rec_lbl.setText(
                f"{header}\nRecommended SSD free space (with 10% buffer): {format_bytes(rec_bytes)} — ⚠ Need ~{format_bytes(shortfall)} more space (choose a larger SSD)"
            )

    def _update_path_example(self) -> None:
        dest = self.dest_edit.text().strip() or r"E:\Lightroom_Backup"
        raw_sub = self.raw_dir_edit.text().strip() or "RAW"
        jpeg_sub = self.jpeg_dir_edit.text().strip() or "JPEG_Edits"
        self.path_preview_lbl.setText(
            f"{dest}\\<Folder>\\<Subcategory>\\<Album>\\{raw_sub}\\IMG_1234.CR3\n"
            f"{dest}\\<Folder>\\<Subcategory>\\<Album>\\{jpeg_sub}\\IMG_1234.jpg"
        )

    def _on_browse_dest(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Select Destination Folder (SSD or Hard Drive)",
            self.dest_edit.text().strip() or str(Path.home()),
        )
        if chosen:
            self.dest_edit.setText(chosen)

    def _selected_album_ids(self) -> set[str]:
        selected: set[str] = set()

        def walk(item: QTreeWidgetItem) -> None:
            node_id = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(node_id, str) and item.checkState(0) == Qt.CheckState.Checked:
                selected.add(node_id)
            for idx in range(item.childCount()):
                walk(item.child(idx))

        for i in range(self.album_tree.topLevelItemCount()):
            walk(self.album_tree.topLevelItem(i))
        return selected

    def _build_config(self) -> SyncConfig | None:
        dest_str = self.dest_edit.text().strip()
        if not dest_str:
            QMessageBox.warning(self, "Missing Destination", "Please select a destination folder on your SSD or hard drive.")
            return None
        if not self.dl_originals_chk.isChecked() and not self.dl_jpegs_chk.isChecked():
            QMessageBox.warning(
                self,
                "Nothing Selected to Download",
                "Enable at least one of Original RAW files or Edited JPEGs.",
            )
            return None

        selected = self._selected_album_ids()
        if not selected and not self.include_unsorted_chk.isChecked():
            QMessageBox.warning(
                self,
                "No Albums Selected",
                "Select at least one Folder/Album in the tree (or enable Unsorted photos).",
            )
            return None

        return SyncConfig(
            destination_dir=Path(dest_str),
            selected_album_ids=selected,
            include_unsorted=self.include_unsorted_chk.isChecked(),
            raw_subfolder_name=self.raw_dir_edit.text().strip() or "RAW",
            jpeg_edits_subfolder_name=self.jpeg_dir_edit.text().strip() or "JPEG_Edits",
            other_originals_subfolder_name=self.other_dir_edit.text().strip() or "Originals_NonRAW",
            download_originals=self.dl_originals_chk.isChecked(),
            download_jpeg_edits=self.dl_jpegs_chk.isChecked(),
            request_fullsize_generation=self.fullsize_chk.isChecked(),
            save_metadata_json=self.metadata_chk.isChecked(),
            skip_existing=self.skip_existing_chk.isChecked(),
            max_workers=self.workers_spin.value(),
            max_download_mbps=float(self.speed_spin.value()),
        )

    # ---- Tree Population ----

    def _populate_tree(self, roots: list[AlbumNode]) -> None:
        self.album_tree.blockSignals(True)
        self.album_tree.clear()

        def add_node(node: AlbumNode, parent_item: QTreeWidgetItem | None) -> None:
            kind = "Folder" if node.is_folder else "Album"
            item = QTreeWidgetItem([node.name, kind])
            item.setData(0, Qt.ItemDataRole.UserRole, node.id)
            flags = item.flags() | Qt.ItemFlag.ItemIsUserCheckable
            if node.is_folder:
                flags |= Qt.ItemFlag.ItemIsAutoTristate
                item.setForeground(0, QColor("#93c5fd"))
            item.setFlags(flags)
            item.setCheckState(0, Qt.CheckState.Checked)

            if parent_item is None:
                self.album_tree.addTopLevelItem(item)
            else:
                parent_item.addChild(item)

            for child in node.children:
                add_node(child, item)

        for root in roots:
            add_node(root, None)

        self.album_tree.expandAll()
        self.album_tree.blockSignals(False)
        self._invalidate_plan()

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.album_tree.blockSignals(True)
        for i in range(self.album_tree.topLevelItemCount()):
            self.album_tree.topLevelItem(i).setCheckState(0, state)
        self.album_tree.blockSignals(False)
        self._invalidate_plan()

    def _apply_tree_filter(self, query: str) -> None:
        q = query.strip().lower()

        def filter_item(item: QTreeWidgetItem) -> bool:
            matches_self = not q or (q in item.text(0).lower())
            any_child_visible = False
            for idx in range(item.childCount()):
                if filter_item(item.child(idx)):
                    any_child_visible = True
            visible = matches_self or any_child_visible
            item.setHidden(not visible)
            return visible

        for i in range(self.album_tree.topLevelItemCount()):
            filter_item(self.album_tree.topLevelItem(i))

    # ---- Worker Actions ----

    def _launch_thread(self, worker: QObject) -> QThread:
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        self._active_thread = thread
        self._active_worker = worker
        return thread

    def _cleanup_thread(self) -> None:
        if self._active_thread is not None:
            thread = self._active_thread
            thread.quit()
            if not thread.wait(8000):
                self._cancel_event.set()
                thread.quit()
                while thread.isRunning():
                    QApplication.processEvents()
                    if thread.wait(100):
                        break
            self._active_thread = None
            self._active_worker = None

    def _cleanup_size_thread(self) -> None:
        self._size_cancel_event.set()
        if self._size_thread is not None:
            thread = self._size_thread
            thread.quit()
            if not thread.wait(5000):
                while thread.isRunning():
                    QApplication.processEvents()
                    if thread.wait(100):
                        break
            self._size_thread = None
            self._size_worker = None
        self.scan_size_btn.setText("Measure Exact Size")
        self.scan_size_btn.setEnabled(bool(self.session and self.session.is_complete()))

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._persist_ui_settings()
        self._speed_poll_timer.stop()
        self._cleanup_size_thread()
        self._cancel_event.set()
        self._pause_event.clear()
        self._cleanup_thread()
        super().closeEvent(event)

    def _on_sign_in(self) -> None:
        self._cancel_event.clear()
        self._ready_to_capture_event.clear()
        self.capture_btn.setEnabled(False)
        self._set_busy(True)
        self.output_tabs.setCurrentWidget(self.log_text)
        self._append_log("Opening clean Chrome browser for Adobe Lightroom login...")

        worker = AuthWorker(self._cancel_event, self._ready_to_capture_event)
        thread = self._launch_thread(worker)
        worker.status.connect(self._append_log)
        worker.browser_opened.connect(self._on_browser_opened)
        worker.finished_ok.connect(self._on_auth_success)
        worker.cancelled.connect(self._on_worker_cancelled)
        worker.failed.connect(self._on_worker_error)
        thread.start()

    def _on_browser_opened(self) -> None:
        self.capture_btn.setEnabled(True)
        self.stats_lbl.setText(
            "Sign in to Lightroom in Chrome, then click '2. Capture Session (After Login)'."
        )

    def _on_capture_session_ready(self) -> None:
        self.capture_btn.setEnabled(False)
        self._append_log("Capturing Lightroom session from Chrome...")
        self._ready_to_capture_event.set()

    def _on_auth_success(self, session: AuthSession) -> None:
        self._cleanup_thread()
        self.capture_btn.setEnabled(False)
        self.session = session
        self._refresh_connection_badge()
        self._set_busy(False)
        self._append_log("Signed in! Loading your Lightroom Folders and Albums...")
        self._on_load_library()

    def _on_sign_out(self) -> None:
        self._cleanup_size_thread()
        clear_session()
        self.session = None
        self.roots = []
        self.nodes_by_id = {}
        self.last_plan = None
        self.cloud_estimate = None
        self.scan_size_btn.setEnabled(False)
        self.album_tree.clear()
        self._refresh_connection_badge()
        self._update_storage_recommendation()
        self._append_log("Cleared saved session token.")

    def _on_load_library(self) -> None:
        if not self.session or not self.session.is_complete():
            QMessageBox.information(self, "Sign In Required", "Please sign in via Browser first.")
            return
        self._cleanup_size_thread()
        self._cancel_event.clear()
        self._set_busy(True)
        self.creature_widget.start_scanning("Scanning Lightroom folders & albums...")
        self.output_tabs.setCurrentWidget(self.log_text)

        worker = LoadLibraryWorker(self.session, cancel_event=self._cancel_event)
        thread = self._launch_thread(worker)
        worker.status.connect(self._append_log)
        worker.finished_ok.connect(self._on_library_loaded)
        worker.cancelled.connect(self._on_worker_cancelled)
        worker.auth_expired.connect(self._on_auth_expired)
        worker.failed.connect(self._on_worker_error)
        thread.start()

    def _on_library_loaded(
        self,
        session: AuthSession,
        roots: list[AlbumNode],
        nodes_by_id: dict[str, AlbumNode],
        estimate: StorageEstimate | None,
    ) -> None:
        self._cleanup_thread()
        self.session = session
        self.roots = roots
        self.nodes_by_id = nodes_by_id
        self.cloud_estimate = estimate
        self._refresh_connection_badge()
        self._populate_tree(roots)
        self._set_busy(False)
        self.creature_widget.stop_scanning()
        self.scan_size_btn.setEnabled(True)
        self._update_storage_recommendation()

        folder_count = sum(1 for n in nodes_by_id.values() if n.is_folder)
        album_count = sum(1 for n in nodes_by_id.values() if not n.is_folder)
        self._append_log(
            f"Loaded {folder_count} folder(s) and {album_count} album(s) from Lightroom."
        )
        if estimate is not None:
            rec = estimate.recommended_bytes(
                include_originals=self.dl_originals_chk.isChecked(),
                include_jpegs=self.dl_jpegs_chk.isChecked(),
            )
            self._append_log(
                f"Cloud library: {estimate.total_items:,} items — recommended SSD space ~{format_bytes(rec)}."
            )
            if not estimate.is_exact:
                self._on_scan_cloud_size()
        self.stats_lbl.setText(f"Library ready: {folder_count} folders, {album_count} albums.")

    def _on_scan_cloud_size(self) -> None:
        if not self.session or not self.session.is_complete():
            return
        self._cleanup_size_thread()
        self._size_cancel_event.clear()
        self.scan_size_btn.setEnabled(False)
        self.scan_size_btn.setText("Measuring...")
        self.creature_widget.start_scanning("Measuring total cloud storage...")

        worker = CloudSizeWorker(self.session, self._size_cancel_event)
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        self._size_thread = thread
        self._size_worker = worker

        worker.progress.connect(self._on_cloud_size_progress)
        worker.finished_ok.connect(self._on_cloud_size_finished)
        worker.failed.connect(self._on_cloud_size_failed)
        thread.start()

    def _on_cloud_size_progress(self, seen: int, total: int) -> None:
        self.scan_size_btn.setText(f"Measuring ({seen:,}/{total:,})")

    def _on_cloud_size_finished(self, estimate: StorageEstimate) -> None:
        self._cleanup_size_thread()
        self.cloud_estimate = estimate
        self.scan_size_btn.setText("Measure Exact Size")
        self.scan_size_btn.setEnabled(True)
        self.creature_widget.stop_scanning()
        self._update_storage_recommendation()
        rec = estimate.recommended_bytes(
            include_originals=self.dl_originals_chk.isChecked(),
            include_jpegs=self.dl_jpegs_chk.isChecked(),
        )
        self._append_log(
            f"Exact cloud library scan complete: {estimate.total_items:,} items, "
            f"{format_bytes(estimate.originals_bytes)} originals + "
            f"~{format_bytes(estimate.estimated_jpegs_bytes)} est. JPEGs "
            f"(recommended free space: {format_bytes(rec)})."
        )

    def _on_cloud_size_failed(self, message: str) -> None:
        self._cleanup_size_thread()
        self.scan_size_btn.setText("Measure Exact Size")
        self.scan_size_btn.setEnabled(bool(self.session and self.session.is_complete()))
        self.creature_widget.stop_scanning()
        self._append_log(f"Cloud size scan note: {message}")

    def _on_preview_plan(self) -> None:
        if not self.session or not self.session.is_complete():
            QMessageBox.information(self, "Sign In Required", "Please sign in and load your library first.")
            return
        config = self._build_config()
        if config is None:
            return

        self._cancel_event.clear()
        self._set_busy(True)
        self.creature_widget.start_scanning("Scanning selected albums...")
        self.output_tabs.setCurrentWidget(self.plan_text)
        self.plan_text.setPlainText("Scanning selected albums in Lightroom Cloud...")

        worker = PlanWorker(self.session, self.nodes_by_id, config, self._cancel_event)
        thread = self._launch_thread(worker)
        worker.status.connect(self._append_log)
        worker.finished_ok.connect(self._on_plan_ready)
        worker.cancelled.connect(self._on_worker_cancelled)
        worker.auth_expired.connect(self._on_auth_expired)
        worker.failed.connect(self._on_worker_error)
        thread.start()

    def _on_plan_ready(self, plan: SyncPlan) -> None:
        self._cleanup_thread()
        self.last_plan = plan
        self._set_busy(False)
        self.creature_widget.stop_scanning()
        self._render_plan(plan)

    def _render_plan(self, plan: SyncPlan) -> None:
        pending = len(plan.tasks) - plan.already_synced_count
        lines = [
            "=== DRY-RUN ORGANIZATION PREVIEW ===",
            f"Albums / Targets:        {plan.album_count}",
            f"Unique Cloud Photos:     {plan.unique_asset_count}",
            f"Camera RAW Originals:    {plan.raw_count}",
            f"Non-RAW Originals:       {plan.other_original_count}",
            f"Edited JPEG Renditions:  {plan.jpeg_edit_count}",
            f"Already Synced (Skip):   {plan.already_synced_count}",
            f"Files To Download Now:   {pending}",
            f"Pending Originals Size:  {format_bytes(plan.pending_originals_bytes)}",
            f"Est. JPEG Edits Size:    ~{format_bytes(plan.pending_estimated_jpegs_bytes)}",
            f"Recommended SSD Space:   {format_bytes(plan.recommended_free_bytes)} (incl. 10% buffer)",
            "",
            "Target Folders:",
        ]
        for folder in plan.folder_preview:
            lines.append(f"  - {folder}/")
        self.plan_text.setPlainText("\n".join(lines))
        self.stats_lbl.setText(
            f"Plan ready: {pending} file(s) to download (~{format_bytes(plan.recommended_free_bytes)} recommended), {plan.already_synced_count} already synced."
        )
        self._update_storage_recommendation()

    def _on_start_sync(self) -> None:
        if not self.session or not self.session.is_complete():
            QMessageBox.information(self, "Sign In Required", "Please sign in and load your library first.")
            return
        config = self._build_config()
        if config is None:
            return

        self._pause_event.clear()
        self._cancel_event.clear()
        self._persist_ui_settings()
        self._bandwidth_limiter.set_limit_mbps(float(config.max_download_mbps))
        self.pause_btn.setText("Pause")
        self.progress_bar.setValue(0)
        self.creature_widget.reset_idle()
        self.creature_widget.set_speed_limit_mbps(float(config.max_download_mbps))
        if self.last_plan is None:
            self.creature_widget.start_scanning("Scanning albums before sync...")
        else:
            self.creature_widget.start_sync()
        self.worker_desk_widget.set_paused(False)
        self.worker_desk_widget.set_syncing(True)
        self._speed_poll_timer.start()
        self._set_busy(True, syncing=True)
        self.output_tabs.setCurrentWidget(self.log_text)
        self._append_log(f"Starting sync to {config.destination_dir} ...")

        worker = SyncWorker(
            self.session,
            self.nodes_by_id,
            config,
            self._pause_event,
            self._cancel_event,
            bandwidth_limiter=self._bandwidth_limiter,
            existing_plan=self.last_plan,
        )
        thread = self._launch_thread(worker)
        worker.status.connect(self._append_log)
        worker.plan_ready.connect(self._render_plan_during_sync)
        worker.progress.connect(self._on_sync_progress)
        worker.finished_ok.connect(self._on_sync_finished)
        worker.cancelled.connect(self._on_worker_cancelled)
        worker.auth_expired.connect(self._on_auth_expired)
        worker.failed.connect(self._on_worker_error)
        thread.start()

    def _render_plan_during_sync(self, plan: SyncPlan) -> None:
        self.last_plan = plan
        self._render_plan(plan)
        self.creature_widget.start_sync()
        if self._pause_event.is_set():
            self.creature_widget.set_paused(True)

    def _on_toggle_pause(self) -> None:
        if self._pause_event.is_set():
            self._pause_event.clear()
            self.pause_btn.setText("Pause")
            self.creature_widget.set_paused(False)
            self.worker_desk_widget.set_paused(False)
            self._append_log("Resumed downloads.")
        else:
            self._pause_event.set()
            self.pause_btn.setText("Resume")
            self.creature_widget.set_paused(True)
            self.worker_desk_widget.set_paused(True)
            self._append_log("Paused after active transfers complete...")

    def _on_stop(self) -> None:
        self._cancel_event.set()
        self._pause_event.clear()
        self.capture_btn.setEnabled(False)
        self.creature_widget.stop_scanning()
        self.creature_widget.finish_sync(cancelled=True)
        self.worker_desk_widget.set_syncing(False)
        self._append_log("Stop requested — finishing active operation cleanly...")
        self.stop_btn.setEnabled(False)

    def _on_sync_progress(self, stats: SyncStats, message: str) -> None:
        if stats.total > 0:
            pct = int((stats.completed / stats.total) * 100)
            self.progress_bar.setValue(pct)
        if stats.last_event == "downloading":
            self.creature_widget.notify_downloading(stats.last_role, stats.last_album)
        elif stats.last_event == "downloaded":
            self.creature_widget.notify_item_downloaded(stats.last_role, stats.last_album)
        self.stats_lbl.setText(
            f"Progress: {stats.completed}/{stats.total} | "
            f"Downloaded: {stats.downloaded} | Skipped: {stats.skipped} | "
            f"Failed: {stats.failed} | Saved: {format_bytes(stats.bytes_written)}"
        )
        if message:
            self._append_log(message)

    def _on_sync_finished(self, stats: SyncStats) -> None:
        self._cleanup_thread()
        self._speed_poll_timer.stop()
        self.live_speed_lbl.setText("Live: idle")
        self._set_busy(False)
        # Invalidate cached plan so subsequent Start clicks re-verify manifest/skipped items
        self.last_plan = None
        self._update_disk_space()
        self.creature_widget.finish_sync(cancelled=self._cancel_event.is_set())
        self.worker_desk_widget.set_syncing(False)
        if stats.total > 0 and not self._cancel_event.is_set():
            self.progress_bar.setValue(100)
        summary = (
            f"Finished! Downloaded {stats.downloaded}, Skipped {stats.skipped}, "
            f"Failed {stats.failed} ({format_bytes(stats.bytes_written)} written)."
        )
        self._append_log(summary)
        self.stats_lbl.setText(summary)
        if stats.failed == 0 and not self._cancel_event.is_set():
            QMessageBox.information(self, "Sync Complete", summary)

    def _on_worker_cancelled(self, message: str) -> None:
        self._cleanup_thread()
        self._speed_poll_timer.stop()
        self.live_speed_lbl.setText("Live: idle")
        self.capture_btn.setEnabled(False)
        self.last_plan = None
        self._set_busy(False)
        self.creature_widget.stop_scanning()
        self.creature_widget.finish_sync(cancelled=True)
        self.worker_desk_widget.set_syncing(False)
        self._append_log(message)
        self.stats_lbl.setText(message)

    def _on_auth_expired(self, message: str) -> None:
        self._cleanup_thread()
        self._speed_poll_timer.stop()
        self.live_speed_lbl.setText("Live: idle")
        self.last_plan = None
        self._set_busy(False)
        self.creature_widget.finish_sync(cancelled=True)
        self.worker_desk_widget.set_syncing(False)
        self._append_log(f"AUTH EXPIRED: {message}")
        QMessageBox.warning(
            self,
            "Adobe Session Expired",
            f"{message}\n\nClick 'Sign In via Browser' to refresh your session, then click Start again (completed files will be skipped automatically).",
        )

    def _on_worker_error(self, message: str) -> None:
        self._cleanup_thread()
        self._speed_poll_timer.stop()
        self.live_speed_lbl.setText("Live: idle")
        self.capture_btn.setEnabled(False)
        self.last_plan = None
        self._set_busy(False)
        self.creature_widget.finish_sync(cancelled=True)
        self.worker_desk_widget.set_syncing(False)
        self._append_log(f"ERROR: {message}")
        QMessageBox.critical(self, "Operation Failed", message)


def _resolve_icon_path() -> Path | None:
    """Locate the application `.ico` file when running from source or PyInstaller."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / "dark_room_vault.ico")
    candidates.append(Path(__file__).resolve().parents[2] / "assets" / "dark_room_vault.ico")
    for path in candidates:
        if path.exists():
            return path
    return None


def run_gui() -> int:
    """Launch the PySide6 desktop GUI."""
    if QApplication.instance() is None:
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(_DARK_STYLESHEET)
    icon_path = _resolve_icon_path()
    if icon_path is not None:
        app.setWindowIcon(QIcon(str(icon_path)))
    window = DarkRoomVaultWindow()
    window.show()
    return app.exec()
