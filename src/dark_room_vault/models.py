"""Core data models for Dark Room Vault."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class AuthSession:
    """Captured Lightroom Web authentication session."""

    access_token: str
    api_key: str
    base_url: str = "https://photos.adobe.io"
    catalog_id: str | None = None
    user_email: str | None = None
    captured_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    extra_headers: dict[str, str] = field(default_factory=dict)

    def is_complete(self) -> bool:
        """Return True when required bearer token and API key are present."""
        return bool(self.access_token and self.api_key and self.base_url)

    def to_dict(self) -> dict[str, Any]:
        """Serialize session metadata to a JSON-compatible dictionary."""
        return {
            "access_token": self.access_token,
            "api_key": self.api_key,
            "base_url": self.base_url,
            "catalog_id": self.catalog_id,
            "user_email": self.user_email,
            "captured_at": self.captured_at,
            "extra_headers": dict(self.extra_headers),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AuthSession:
        """Deserialize session metadata from a dictionary."""
        return cls(
            access_token=str(data.get("access_token", "")),
            api_key=str(data.get("api_key", "")),
            base_url=str(data.get("base_url") or "https://photos.adobe.io").rstrip("/"),
            catalog_id=data.get("catalog_id"),
            user_email=data.get("user_email"),
            captured_at=str(
                data.get("captured_at") or datetime.now(timezone.utc).isoformat()
            ),
            extra_headers=dict(data.get("extra_headers") or {}),
        )


@dataclass(slots=True)
class AlbumNode:
    """Represents a Lightroom Folder (collection_set) or Album (collection)."""

    id: str
    name: str
    subtype: str  # "collection_set" (folder/subcategory) or "collection" (album)
    parent_id: str | None = None
    created: str | None = None
    updated: str | None = None
    asset_count: int | None = None
    relative_path: Path = field(default_factory=Path)
    children: list[AlbumNode] = field(default_factory=list)

    @property
    def is_folder(self) -> bool:
        """Return True when this node is a folder/collection_set."""
        return self.subtype in {"collection_set", "folder"}


@dataclass(slots=True)
class AssetRecord:
    """Represents a photo or video asset in a Lightroom catalog."""

    id: str
    filename: str
    file_format: str = ""
    media_type: str = "image"
    capture_date: str | None = None
    file_size: int | None = None
    is_raw: bool = False
    has_edits: bool = False
    links: dict[str, Any] = field(default_factory=dict)
    raw_payload: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class SyncConfig:
    """User configuration controlling local organization and downloads."""

    destination_dir: Path
    selected_album_ids: set[str] = field(default_factory=set)
    include_unsorted: bool = False
    unsorted_folder_name: str = "Unsorted_No_Album"
    raw_subfolder_name: str = "RAW"
    jpeg_edits_subfolder_name: str = "JPEG_Edits"
    other_originals_subfolder_name: str = "Originals_NonRAW"
    download_originals: bool = True
    download_jpeg_edits: bool = True
    preferred_renditions: tuple[str, ...] = ("fullsize", "2560", "2048", "1280")
    request_fullsize_generation: bool = True
    save_metadata_json: bool = False
    skip_existing: bool = True
    max_workers: int = 3
    max_download_mbps: float = 0.0  # 0.0 = unlimited


@dataclass(slots=True)
class DownloadTask:
    """Single planned file transfer to local disk/SSD."""

    asset: AssetRecord
    album_id: str
    album_rel_path: Path
    role: str  # "raw", "other_original", "jpeg_edit"
    target_path: Path
    is_already_synced: bool = False


@dataclass(slots=True)
class CatalogCounts:
    """Quick asset counts returned by `/v2/catalogs/{id}/assets/count`."""

    total_count: int = 0
    image_count: int = 0
    video_count: int = 0


@dataclass(slots=True)
class StorageEstimate:
    """Estimated or exact download footprint and recommended local free space."""

    total_items: int = 0
    image_count: int = 0
    video_count: int = 0
    originals_bytes: int = 0
    estimated_jpegs_bytes: int = 0
    is_exact: bool = False
    scope_label: str = "Cloud Library"

    def recommended_bytes(
        self,
        *,
        include_originals: bool = True,
        include_jpegs: bool = True,
        buffer_ratio: float = 0.10,
    ) -> int:
        """Return recommended free bytes including safety headroom."""
        base = 0
        if include_originals:
            base += self.originals_bytes
        if include_jpegs:
            base += self.estimated_jpegs_bytes
        if base <= 0:
            return 0
        return int(base * (1.0 + buffer_ratio))


@dataclass(slots=True)
class SyncPlan:
    """Dry-run summary and concrete task list before downloading."""

    tasks: list[DownloadTask] = field(default_factory=list)
    album_count: int = 0
    unique_asset_count: int = 0
    raw_count: int = 0
    other_original_count: int = 0
    jpeg_edit_count: int = 0
    already_synced_count: int = 0
    pending_originals_bytes: int = 0
    pending_estimated_jpegs_bytes: int = 0
    recommended_free_bytes: int = 0
    folder_preview: list[str] = field(default_factory=list)


@dataclass(slots=True)
class SyncStats:
    """Live progress and final completion metrics."""

    total: int = 0
    completed: int = 0
    downloaded: int = 0
    skipped: int = 0
    failed: int = 0
    bytes_written: int = 0
    errors: list[str] = field(default_factory=list)
    last_event: str = ""
    last_album: str = ""
    last_role: str = ""
    last_filename: str = ""
