"""Download planning, SQLite resume manifest, and multi-threaded sync execution."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .api_client import LightroomAuthExpiredError, LightroomClient
from .models import (
    AlbumNode,
    AssetRecord,
    AuthSession,
    DownloadTask,
    SyncConfig,
    SyncPlan,
    SyncStats,
)
from .rate_limiter import BandwidthLimiter
from .tree_builder import collect_album_ids_from_selection
from .utils import (
    estimate_jpeg_edit_bytes,
    estimate_original_fallback_bytes,
    sanitize_filename,
    sanitize_path_component,
)

MANIFEST_FILENAME = "lightroom_manifest.db"


class ManifestStore:
    """Thread-safe SQLite manifest tracking completed downloads for resume/dedup."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS synced_files (
                    asset_id TEXT NOT NULL,
                    album_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    local_path TEXT NOT NULL,
                    file_size INTEGER,
                    rendition_type TEXT,
                    synced_at TEXT NOT NULL,
                    PRIMARY KEY (asset_id, album_id, role)
                )
                """
            )
            self._conn.commit()

    def close(self) -> None:
        """Close the SQLite connection."""
        with self._lock:
            self._conn.close()

    def get_record(
        self,
        asset_id: str,
        album_id: str,
        role: str,
    ) -> tuple[str, int | None] | None:
        """Return `(local_path, file_size)` if already recorded, else None."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT local_path, file_size
                FROM synced_files
                WHERE asset_id = ? AND album_id = ? AND role = ?
                """,
                (asset_id, album_id, role),
            ).fetchone()
        if not row:
            return None
        return str(row[0]), (int(row[1]) if row[1] is not None else None)

    def mark_synced(
        self,
        *,
        asset_id: str,
        album_id: str,
        role: str,
        local_rel_path: str,
        file_size: int,
        rendition_type: str | None = None,
    ) -> None:
        """Insert or update a completed download entry."""
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO synced_files (
                    asset_id, album_id, role, local_path, file_size, rendition_type, synced_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(asset_id, album_id, role) DO UPDATE SET
                    local_path = excluded.local_path,
                    file_size = excluded.file_size,
                    rendition_type = excluded.rendition_type,
                    synced_at = excluded.synced_at
                """,
                (asset_id, album_id, role, local_rel_path, file_size, rendition_type, now),
            )
            self._conn.commit()


def _allocate_unique_path(
    desired_path: Path,
    *,
    asset_id: str,
    claimed_paths: dict[Path, str],
) -> Path:
    """Avoid overwriting a different asset that happens to share the same filename."""
    candidate = desired_path
    existing_owner = claimed_paths.get(candidate)
    if existing_owner is None or existing_owner == asset_id:
        claimed_paths[candidate] = asset_id
        return candidate

    stem = desired_path.stem
    suffix = desired_path.suffix
    short_id = asset_id[:6]
    candidate = desired_path.with_name(f"{stem}_{short_id}{suffix}")
    counter = 2
    while candidate in claimed_paths and claimed_paths[candidate] != asset_id:
        candidate = desired_path.with_name(f"{stem}_{short_id}_{counter}{suffix}")
        counter += 1
    claimed_paths[candidate] = asset_id
    return candidate


def _is_task_already_synced(
    task_target: Path,
    *,
    dest_root: Path,
    asset_id: str,
    album_id: str,
    role: str,
    manifest: ManifestStore | None,
) -> bool:
    """Check if the target file already exists on disk (and matches manifest if present)."""
    if manifest is not None:
        rec = manifest.get_record(asset_id, album_id, role)
        if rec is not None:
            rel_path_str, recorded_size = rec
            recorded_abs = dest_root / rel_path_str
            if recorded_abs.exists() and recorded_abs.is_file():
                if recorded_size is None or recorded_abs.stat().st_size == recorded_size:
                    return True
    if task_target.exists() and task_target.is_file() and task_target.stat().st_size > 0:
        return True
    return False


def build_sync_plan(
    client: LightroomClient,
    nodes_by_id: dict[str, AlbumNode],
    config: SyncConfig,
    *,
    manifest: ManifestStore | None = None,
    status_callback: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> SyncPlan:
    """Inspect selected albums (and optionally unsorted assets) and build a `SyncPlan`."""

    def emit(msg: str) -> None:
        if status_callback:
            status_callback(msg)

    selected_albums = collect_album_ids_from_selection(
        config.selected_album_ids,
        nodes_by_id,
    )

    album_assets_map: list[tuple[str, Path, list[AssetRecord]]] = []
    seen_in_albums: set[str] = set()

    for idx, album in enumerate(selected_albums, start=1):
        if cancel_event and cancel_event.is_set():
            raise InterruptedError("Plan generation cancelled.")
        emit(f"Scanning album {idx}/{len(selected_albums)}: {album.relative_path}")
        assets = client.list_album_assets(album.id)
        album.asset_count = len(assets)
        album_assets_map.append((album.id, album.relative_path, assets))
        for asset in assets:
            seen_in_albums.add(asset.id)

    if config.include_unsorted:
        if cancel_event and cancel_event.is_set():
            raise InterruptedError("Plan generation cancelled.")
        selected_id_set = {album.id for album in selected_albums}
        other_albums = [
            node
            for node in nodes_by_id.values()
            if not node.is_folder and node.id not in selected_id_set
        ]
        seen_in_any_album = set(seen_in_albums)
        for idx, album in enumerate(other_albums, start=1):
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("Plan generation cancelled.")
            emit(
                f"Checking remaining album {idx}/{len(other_albums)} to exclude from Unsorted: {album.name}"
            )
            for asset in client.list_album_assets(album.id):
                seen_in_any_album.add(asset.id)

        emit("Scanning catalog for photos not assigned to any album...")
        all_assets = client.list_all_assets()
        unsorted = [a for a in all_assets if a.id not in seen_in_any_album]
        if unsorted:
            unsorted_rel = Path(
                sanitize_path_component(config.unsorted_folder_name, fallback="Unsorted")
            )
            album_assets_map.append(("__unsorted__", unsorted_rel, unsorted))

    plan = SyncPlan(album_count=len(album_assets_map))
    unique_assets: set[str] = set()
    claimed_paths: dict[Path, str] = {}
    folder_preview_set: set[str] = set()

    raw_dir_name = sanitize_path_component(config.raw_subfolder_name, fallback="RAW")
    jpeg_dir_name = sanitize_path_component(
        config.jpeg_edits_subfolder_name, fallback="JPEG_Edits"
    )
    other_dir_name = sanitize_path_component(
        config.other_originals_subfolder_name, fallback="Originals_NonRAW"
    )

    for album_id, album_rel_path, assets in album_assets_map:
        album_root = config.destination_dir / album_rel_path
        folder_preview_set.add(str(album_rel_path))

        for asset in assets:
            unique_assets.add(asset.id)

            if config.download_originals:
                if asset.is_raw:
                    sub = raw_dir_name
                    role = "raw"
                else:
                    sub = other_dir_name
                    role = "other_original"

                desired = album_root / sub / sanitize_filename(asset.filename)
                target = _allocate_unique_path(
                    desired, asset_id=asset.id, claimed_paths=claimed_paths
                )
                synced = (
                    config.skip_existing
                    and _is_task_already_synced(
                        target,
                        dest_root=config.destination_dir,
                        asset_id=asset.id,
                        album_id=album_id,
                        role=role,
                        manifest=manifest,
                    )
                )
                plan.tasks.append(
                    DownloadTask(
                        asset=asset,
                        album_id=album_id,
                        album_rel_path=album_rel_path,
                        role=role,
                        target_path=target,
                        is_already_synced=synced,
                    )
                )
                if role == "raw":
                    plan.raw_count += 1
                else:
                    plan.other_original_count += 1
                if synced:
                    plan.already_synced_count += 1
                else:
                    plan.pending_originals_bytes += asset.file_size or estimate_original_fallback_bytes(
                        asset.is_raw, asset.media_type
                    )

            if config.download_jpeg_edits and asset.media_type.lower() != "video":
                stem = Path(sanitize_filename(asset.filename)).stem
                jpeg_name = sanitize_filename(f"{stem}.jpg", default_ext="jpg")
                desired_jpeg = album_root / jpeg_dir_name / jpeg_name
                target_jpeg = _allocate_unique_path(
                    desired_jpeg, asset_id=asset.id, claimed_paths=claimed_paths
                )
                synced_jpeg = (
                    config.skip_existing
                    and _is_task_already_synced(
                        target_jpeg,
                        dest_root=config.destination_dir,
                        asset_id=asset.id,
                        album_id=album_id,
                        role="jpeg_edit",
                        manifest=manifest,
                    )
                )
                plan.tasks.append(
                    DownloadTask(
                        asset=asset,
                        album_id=album_id,
                        album_rel_path=album_rel_path,
                        role="jpeg_edit",
                        target_path=target_jpeg,
                        is_already_synced=synced_jpeg,
                    )
                )
                plan.jpeg_edit_count += 1
                if synced_jpeg:
                    plan.already_synced_count += 1
                else:
                    plan.pending_estimated_jpegs_bytes += estimate_jpeg_edit_bytes(asset.file_size)

    plan.unique_asset_count = len(unique_assets)
    plan.folder_preview = sorted(folder_preview_set)
    total_pending = plan.pending_originals_bytes + plan.pending_estimated_jpegs_bytes
    plan.recommended_free_bytes = int(total_pending * 1.10) if total_pending > 0 else 0
    return plan


class SyncRunner:
    """Executes a `SyncPlan` with pause, cancel, resume, and thread-pool concurrency."""

    def __init__(
        self,
        session: AuthSession,
        config: SyncConfig,
        *,
        client_factory: Callable[[AuthSession], LightroomClient] | None = None,
    ) -> None:
        self.session = session
        self.config = config
        self._client_factory = client_factory

    def run(
        self,
        plan: SyncPlan,
        *,
        manifest: ManifestStore | None = None,
        pause_event: threading.Event | None = None,
        cancel_event: threading.Event | None = None,
        bandwidth_limiter: BandwidthLimiter | None = None,
        progress_callback: Callable[[SyncStats, str], None] | None = None,
    ) -> SyncStats:
        """Download and organize all pending tasks in `plan`."""
        stats = SyncStats(total=len(plan.tasks))
        stats_lock = threading.Lock()
        thread_local = threading.local()
        created_clients: list[LightroomClient] = []
        clients_lock = threading.Lock()
        metadata_written: set[tuple[str, str]] = set()
        metadata_lock = threading.Lock()
        effective_cancel = cancel_event or threading.Event()
        limiter = bandwidth_limiter or BandwidthLimiter(self.config.max_download_mbps)

        def get_thread_client() -> LightroomClient:
            cli = getattr(thread_local, "client", None)
            if cli is None:
                if self._client_factory is not None:
                    cli = self._client_factory(self.session)
                else:
                    cli = LightroomClient(self.session, cancel_event=effective_cancel)
                thread_local.client = cli
                with clients_lock:
                    created_clients.append(cli)
            return cli

        def emit(
            msg: str,
            *,
            event: str = "",
            album_name: str = "",
            role: str = "",
            filename: str = "",
        ) -> None:
            if progress_callback:
                with stats_lock:
                    snapshot = SyncStats(
                        total=stats.total,
                        completed=stats.completed,
                        downloaded=stats.downloaded,
                        skipped=stats.skipped,
                        failed=stats.failed,
                        bytes_written=stats.bytes_written,
                        errors=list(stats.errors[-20:]),
                        last_event=event,
                        last_album=album_name,
                        last_role=role,
                        last_filename=filename,
                    )
                progress_callback(snapshot, msg)

        def execute_task(task: DownloadTask) -> None:
            while pause_event and pause_event.is_set():
                if effective_cancel.is_set():
                    return
                time.sleep(0.25)

            if effective_cancel.is_set():
                return

            album_label = task.album_rel_path.name or str(task.album_rel_path)

            if task.is_already_synced and self.config.skip_existing:
                with stats_lock:
                    stats.completed += 1
                    stats.skipped += 1
                emit(
                    f"Skipped existing: {task.album_rel_path / task.target_path.parent.name / task.target_path.name}",
                    event="skipped",
                    album_name=album_label,
                    role=task.role,
                    filename=task.target_path.name,
                )
                return

            emit(
                "",
                event="downloading",
                album_name=album_label,
                role=task.role,
                filename=task.target_path.name,
            )

            client = get_thread_client()
            rendition_used: str | None = None
            try:
                if task.role in {"raw", "other_original"}:
                    url = client.resolve_master_url(task.asset)
                else:
                    url, rendition_used = client.resolve_rendition_url(
                        task.asset,
                        preferred_renditions=self.config.preferred_renditions,
                        request_fullsize_generation=self.config.request_fullsize_generation,
                    )

                written = client.download_file(
                    url,
                    task.target_path,
                    bandwidth_limiter=limiter,
                    cancel_event=effective_cancel,
                    pause_event=pause_event,
                )

                if self.config.save_metadata_json:
                    meta_key = (task.album_id, task.asset.id)
                    with metadata_lock:
                        should_write = meta_key not in metadata_written
                        if should_write:
                            metadata_written.add(meta_key)
                    if should_write:
                        self._write_metadata_sidecar(task)

                if manifest is not None:
                    rel_str = str(task.target_path.relative_to(self.config.destination_dir))
                    manifest.mark_synced(
                        asset_id=task.asset.id,
                        album_id=task.album_id,
                        role=task.role,
                        local_rel_path=rel_str,
                        file_size=written,
                        rendition_type=rendition_used,
                    )
                task.is_already_synced = True

                with stats_lock:
                    stats.completed += 1
                    stats.downloaded += 1
                    stats.bytes_written += written
                label = f"{task.role}" + (f" [{rendition_used}]" if rendition_used else "")
                emit(
                    f"Saved ({label}): {task.target_path.name}",
                    event="downloaded",
                    album_name=album_label,
                    role=task.role,
                    filename=task.target_path.name,
                )
            except LightroomAuthExpiredError:
                raise
            except InterruptedError:
                return
            except Exception as exc:
                err_msg = f"{task.target_path.name} ({task.role}): {exc}"
                with stats_lock:
                    stats.completed += 1
                    stats.failed += 1
                    stats.errors.append(err_msg)
                emit(
                    f"ERROR: {err_msg}",
                    event="error",
                    album_name=album_label,
                    role=task.role,
                    filename=task.target_path.name,
                )

        max_workers = max(1, min(8, int(self.config.max_workers)))
        try:
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = [executor.submit(execute_task, task) for task in plan.tasks]
                for future in as_completed(futures):
                    try:
                        future.result()
                    except LightroomAuthExpiredError:
                        effective_cancel.set()
                        for pending in futures:
                            pending.cancel()
                        raise
                    if effective_cancel.is_set():
                        for pending in futures:
                            pending.cancel()
                        break
        finally:
            for cli in created_clients:
                try:
                    cli.close()
                except Exception:
                    pass

        return stats

    def _write_metadata_sidecar(self, task: DownloadTask) -> None:
        album_root = self.config.destination_dir / task.album_rel_path
        meta_dir = album_root / "Metadata"
        meta_dir.mkdir(parents=True, exist_ok=True)
        stem = Path(sanitize_filename(task.asset.filename)).stem
        meta_path = meta_dir / f"{stem}_{task.asset.id[:6]}.json"
        meta_path.write_text(
            json.dumps(task.asset.raw_payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
