"""HTTP client for Adobe Lightroom Cloud v2 REST endpoints."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin

import httpx

from .models import AlbumNode, AssetRecord, AuthSession, CatalogCounts, StorageEstimate
from .rate_limiter import BandwidthLimiter
from .utils import (
    estimate_jpeg_edit_bytes,
    estimate_original_fallback_bytes,
    is_raw_format,
    parse_lightroom_json,
    sanitize_filename,
)

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class LightroomApiError(RuntimeError):
    """Raised when Lightroom API returns an unexpected or fatal HTTP error."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class LightroomAuthExpiredError(LightroomApiError):
    """Raised when the Adobe Bearer token is expired or unauthorized (401)."""


def resolve_hal_link(
    link_value: str | dict[str, Any] | None,
    *,
    payload_base: str | None = None,
    current_url: str | None = None,
    api_base_url: str = "https://photos.adobe.io",
) -> str | None:
    """Resolve an Adobe HATEOAS link object or string into an absolute URL."""
    href: str | None = None
    if isinstance(link_value, dict):
        raw_href = link_value.get("href")
        if isinstance(raw_href, str):
            href = raw_href
    elif isinstance(link_value, str):
        href = link_value

    if not href:
        return None
    if href.startswith(("http://", "https://")):
        return href
    if href.startswith("/"):
        return urljoin(api_base_url.rstrip("/") + "/", href)
    anchor = payload_base or current_url or (api_base_url.rstrip("/") + "/v2/")
    if not anchor.endswith("/"):
        anchor = anchor + "/"
    return urljoin(anchor, href)


def parse_album_node(item: dict[str, Any]) -> AlbumNode | None:
    """Convert a Lightroom `/albums` resource object into an `AlbumNode`."""
    album_id = item.get("id")
    if not isinstance(album_id, str) or not album_id:
        return None

    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    subtype = str(item.get("subtype") or payload.get("subtype") or "collection")
    name = str(
        payload.get("name")
        or item.get("name")
        or f"Untitled_{album_id[:8]}"
    ).strip()

    parent_id: str | None = None
    parent_obj = payload.get("parent")
    if isinstance(parent_obj, dict) and isinstance(parent_obj.get("id"), str):
        parent_id = parent_obj["id"]
    elif isinstance(item.get("parent_id"), str):
        parent_id = item["parent_id"]

    asset_count: int | None = None
    user_meta = payload.get("userUpdated")
    _ = user_meta
    if isinstance(payload.get("assetCount"), int):
        asset_count = payload["assetCount"]

    return AlbumNode(
        id=album_id,
        name=name,
        subtype=subtype,
        parent_id=parent_id,
        created=item.get("created"),
        updated=item.get("updated"),
        asset_count=asset_count,
    )


def parse_asset_record(item: dict[str, Any]) -> AssetRecord | None:
    """Convert a Lightroom `/assets` or `/albums/{id}/assets` entry into `AssetRecord`."""
    # Album-asset endpoints often wrap the asset inside `item["asset"]`
    asset_obj = item.get("asset") if isinstance(item.get("asset"), dict) else item
    asset_id = asset_obj.get("id") or item.get("id")
    if not isinstance(asset_id, str) or not asset_id:
        return None

    payload = (
        asset_obj.get("payload") if isinstance(asset_obj.get("payload"), dict) else {}
    )
    subtype = str(
        asset_obj.get("subtype") or payload.get("subtype") or item.get("subtype") or "image"
    ).lower()
    if subtype == "stack" or str(asset_obj.get("type") or "").lower() == "stack":
        return None

    import_src = (
        payload.get("importSource")
        if isinstance(payload.get("importSource"), dict)
        else {}
    )

    media_type = subtype or "image"
    file_format = str(
        import_src.get("fileFormat") or payload.get("fileFormat") or ""
    ).lower()

    raw_filename = (
        import_src.get("fileName")
        or payload.get("fileName")
        or payload.get("name")
        or asset_obj.get("fileName")
        or ""
    )
    filename = sanitize_filename(
        str(raw_filename),
        fallback_stem=f"asset_{asset_id[:10]}",
        default_ext=file_format or ("mp4" if media_type == "video" else "jpg"),
    )

    file_size_val = import_src.get("fileSize") or payload.get("fileSize")
    file_size = int(file_size_val) if isinstance(file_size_val, (int, float)) else None

    capture_date = (
        payload.get("captureDate")
        or import_src.get("importTimestamp")
        or asset_obj.get("created")
    )

    develop = payload.get("develop")
    has_edits = isinstance(develop, dict) and len(develop) > 0

    links: dict[str, Any] = {}
    if isinstance(item.get("links"), dict):
        links.update(item["links"])
    if isinstance(asset_obj.get("links"), dict):
        links.update(asset_obj["links"])

    raw_flag = is_raw_format(
        filename=filename,
        file_format=file_format,
        media_type=media_type,
    )

    return AssetRecord(
        id=asset_id,
        filename=filename,
        file_format=file_format,
        media_type=media_type,
        capture_date=str(capture_date) if capture_date else None,
        file_size=file_size,
        is_raw=raw_flag,
        has_edits=has_edits,
        links=links,
        raw_payload=asset_obj,
    )


class LightroomClient:
    """Thread-safe HTTP client for Adobe Lightroom Cloud catalog & download operations."""

    def __init__(
        self,
        session: AuthSession,
        *,
        timeout: float = 60.0,
        transport: httpx.BaseTransport | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self.session = session
        self._cancel_event = cancel_event
        self._rendition_gen_forbidden = False
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout, connect=20.0),
            follow_redirects=True,
            transport=transport,
        )

    def _sleep_interruptible(self, seconds: float) -> None:
        """Sleep for `seconds` while waking early if cancelled."""
        if seconds <= 0.0:
            if self._cancel_event and self._cancel_event.is_set():
                raise InterruptedError("Operation cancelled.")
            return
        if self._cancel_event is None:
            time.sleep(seconds)
            return
        if self._cancel_event.wait(timeout=seconds):
            raise InterruptedError("Operation cancelled.")

    def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        self._client.close()

    def __enter__(self) -> LightroomClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _auth_headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.session.access_token}",
            "X-API-Key": self.session.api_key,
            "Accept": "application/json",
        }
        headers.update(self.session.extra_headers)
        return headers

    def _request_with_retry(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        max_attempts: int = 4,
    ) -> httpx.Response:
        merged_headers = self._auth_headers()
        if headers:
            merged_headers.update(headers)

        last_exc: Exception | None = None
        for attempt in range(max_attempts):
            if self._cancel_event and self._cancel_event.is_set():
                raise InterruptedError("Operation cancelled.")
            try:
                resp = self._client.request(method, url, headers=merged_headers)
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt + 1 < max_attempts:
                    self._sleep_interruptible(min(8.0, 1.0 * (2**attempt)))
                    continue
                raise LightroomApiError(f"Network error calling {url}: {exc}") from exc

            if resp.status_code == 401:
                raise LightroomAuthExpiredError(
                    "Lightroom session token expired or unauthorized (401). Please sign in again.",
                    status_code=401,
                )

            if resp.status_code in _RETRYABLE_STATUS_CODES and attempt + 1 < max_attempts:
                retry_after = resp.headers.get("Retry-After")
                delay = (
                    min(60.0, float(retry_after))
                    if retry_after and retry_after.replace(".", "", 1).isdigit()
                    else min(12.0, 1.5 * (2**attempt))
                )
                self._sleep_interruptible(delay)
                continue

            return resp

        raise LightroomApiError(f"Request failed for {url}: {last_exc}")

    def _get_json(self, url: str) -> dict[str, Any]:
        resp = self._request_with_retry("GET", url)
        if resp.status_code >= 400:
            raise LightroomApiError(
                f"GET {url} returned HTTP {resp.status_code}: {resp.text[:300]}",
                status_code=resp.status_code,
            )
        data = parse_lightroom_json(resp.text)
        if not isinstance(data, dict):
            raise LightroomApiError(f"Expected JSON object from {url}, got {type(data).__name__}")
        return data

    def verify_and_fill_catalog(self) -> AuthSession:
        """Verify session against `/v2/catalogs` (and `/albums`) and populate `catalog_id`."""
        candidate_bases = [self.session.base_url.rstrip("/")]
        for fallback in ("https://photos.adobe.io", "https://lr.adobe.io"):
            if fallback not in candidate_bases:
                candidate_bases.append(fallback)

        last_err: Exception | None = None
        for base in candidate_bases:
            try:
                if not self.session.catalog_id:
                    data = self._get_json(f"{base}/v2/catalogs")
                    catalog_id = None
                    if isinstance(data.get("id"), str):
                        catalog_id = data["id"]
                    elif isinstance(data.get("resources"), list) and data["resources"]:
                        first = data["resources"][0]
                        if isinstance(first, dict) and isinstance(first.get("id"), str):
                            catalog_id = first["id"]
                    if not catalog_id:
                        raise LightroomApiError("No catalog ID returned by /v2/catalogs")
                    self.session.catalog_id = catalog_id

                # Confirm albums endpoint responds cleanly
                self._get_json(f"{base}/v2/catalogs/{self.session.catalog_id}/albums?limit=1")
                self.session.base_url = base
                return self.session
            except LightroomAuthExpiredError:
                raise
            except Exception as exc:
                last_err = exc
                continue

        raise LightroomApiError(
            f"Could not verify Lightroom catalog with captured session: {last_err}"
        )

    def _paginate_resources(self, first_url: str) -> list[dict[str, Any]]:
        """Follow Adobe HATEOAS `links.next` pagination and collect all resource dicts."""
        items: list[dict[str, Any]] = []
        next_url: str | None = first_url
        seen_urls: set[str] = set()

        while next_url and next_url not in seen_urls:
            seen_urls.add(next_url)
            payload = self._get_json(next_url)
            payload_base = payload.get("base") if isinstance(payload.get("base"), str) else None
            resources = payload.get("resources")
            if isinstance(resources, list):
                for entry in resources:
                    if isinstance(entry, dict):
                        if payload_base and "base" not in entry:
                            entry["base"] = payload_base
                        items.append(entry)

            links = payload.get("links") if isinstance(payload.get("links"), dict) else {}
            next_link = links.get("next")
            next_url = resolve_hal_link(
                next_link,
                payload_base=payload.get("base") if isinstance(payload.get("base"), str) else None,
                current_url=next_url,
                api_base_url=self.session.base_url,
            )

        return items

    def list_albums(self, catalog_id: str | None = None) -> list[AlbumNode]:
        """Fetch all Lightroom folders (`collection_set`) and albums (`collection`)."""
        cid = catalog_id or self.session.catalog_id
        if not cid:
            raise LightroomApiError("catalog_id is required to list albums.")
        url = f"{self.session.base_url}/v2/catalogs/{cid}/albums?limit=100"
        raw_items = self._paginate_resources(url)
        nodes: list[AlbumNode] = []
        for entry in raw_items:
            node = parse_album_node(entry)
            if node is not None:
                nodes.append(node)
        return nodes

    def list_stack_assets(
        self,
        stack_id: str,
        catalog_id: str | None = None,
    ) -> list[AssetRecord]:
        """Expand a Lightroom stack container into its underlying photo/video assets."""
        cid = catalog_id or self.session.catalog_id
        if not cid:
            raise LightroomApiError("catalog_id is required to list stack assets.")
        url = (
            f"{self.session.base_url}/v2/catalogs/{cid}/stacks/{stack_id}/assets"
            "?embed=asset&limit=100"
        )
        try:
            raw_items = self._paginate_resources(url)
        except LightroomApiError as exc:
            if exc.status_code == 404:
                logger.warning("Stack %s returned 404; skipping.", stack_id)
                return []
            raise
        assets: list[AssetRecord] = []
        for entry in raw_items:
            asset = parse_asset_record(entry)
            if asset is not None:
                assets.append(asset)
        return assets

    def list_album_assets(
        self,
        album_id: str,
        catalog_id: str | None = None,
    ) -> list[AssetRecord]:
        """Fetch all assets belonging to a specific album, expanding any stacks."""
        cid = catalog_id or self.session.catalog_id
        if not cid:
            raise LightroomApiError("catalog_id is required to list album assets.")
        url = (
            f"{self.session.base_url}/v2/catalogs/{cid}/albums/{album_id}/assets"
            "?embed=asset&limit=100"
        )
        raw_items = self._paginate_resources(url)
        assets: list[AssetRecord] = []
        seen_ids: set[str] = set()
        for entry in raw_items:
            asset_obj = entry.get("asset") if isinstance(entry.get("asset"), dict) else entry
            subtype = str(
                asset_obj.get("subtype") or entry.get("subtype") or ""
            ).lower()
            if subtype == "stack":
                stack_id = asset_obj.get("id") or entry.get("id")
                if isinstance(stack_id, str) and stack_id:
                    for member in self.list_stack_assets(stack_id, catalog_id=cid):
                        if member.id not in seen_ids:
                            seen_ids.add(member.id)
                            assets.append(member)
                continue

            asset = parse_asset_record(entry)
            if asset is not None and asset.id not in seen_ids:
                seen_ids.add(asset.id)
                assets.append(asset)
        return assets

    def list_all_assets(self, catalog_id: str | None = None) -> list[AssetRecord]:
        """Fetch all assets in the user's catalog."""
        cid = catalog_id or self.session.catalog_id
        if not cid:
            raise LightroomApiError("catalog_id is required to list catalog assets.")
        url = f"{self.session.base_url}/v2/catalogs/{cid}/assets?subtype=image%3Bvideo&exclude=incomplete&limit=500"
        raw_items = self._paginate_resources(url)
        assets: list[AssetRecord] = []
        for entry in raw_items:
            asset = parse_asset_record(entry)
            if asset is not None:
                assets.append(asset)
        return assets

    def get_catalog_counts(self, catalog_id: str | None = None) -> CatalogCounts:
        """Fetch quick total/image/video counts for the catalog."""
        cid = catalog_id or self.session.catalog_id
        if not cid:
            raise LightroomApiError("catalog_id is required to fetch catalog counts.")
        url = (
            f"{self.session.base_url}/v2/catalogs/{cid}/assets/count"
            "?subtype=image%3Bvideo&exclude=incomplete"
        )
        data = self._get_json(url)
        subtypes = data.get("subtype_counts") if isinstance(data.get("subtype_counts"), dict) else {}
        image_count = int(subtypes.get("image") or 0)
        video_count = int(subtypes.get("video") or 0)
        total_count = int(data.get("total_count") or (image_count + video_count))
        return CatalogCounts(
            total_count=total_count,
            image_count=image_count,
            video_count=video_count,
        )

    def estimate_catalog_storage(
        self,
        catalog_id: str | None = None,
        *,
        sample_only: bool = False,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> StorageEstimate:
        """Compute estimated (sampled) or exact storage footprint for the whole cloud catalog."""
        cid = catalog_id or self.session.catalog_id
        if not cid:
            raise LightroomApiError("catalog_id is required to estimate storage.")

        counts = self.get_catalog_counts(cid)
        if counts.total_count == 0:
            return StorageEstimate(
                total_items=0,
                image_count=0,
                video_count=0,
                originals_bytes=0,
                estimated_jpegs_bytes=0,
                is_exact=True,
                scope_label="Entire Cloud Library",
            )

        page_limit = 500
        next_url: str | None = (
            f"{self.session.base_url}/v2/catalogs/{cid}/assets"
            f"?subtype=image%3Bvideo&exclude=incomplete&limit={page_limit}"
        )
        seen_urls: set[str] = set()
        sampled_items = 0
        originals_sum = 0
        jpegs_sum = 0

        while next_url and next_url not in seen_urls:
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("Cloud storage scan cancelled.")
            seen_urls.add(next_url)
            payload = self._get_json(next_url)
            resources = payload.get("resources")
            if isinstance(resources, list):
                for entry in resources:
                    if not isinstance(entry, dict):
                        continue
                    asset = parse_asset_record(entry)
                    if asset is None:
                        continue
                    sampled_items += 1
                    orig_sz = asset.file_size or estimate_original_fallback_bytes(
                        asset.is_raw, asset.media_type
                    )
                    originals_sum += orig_sz
                    if asset.media_type.lower() != "video":
                        jpegs_sum += estimate_jpeg_edit_bytes(orig_sz)

            if progress_callback:
                progress_callback(sampled_items, counts.total_count)

            if sample_only:
                break

            links = payload.get("links") if isinstance(payload.get("links"), dict) else {}
            next_url = resolve_hal_link(
                links.get("next"),
                payload_base=payload.get("base") if isinstance(payload.get("base"), str) else None,
                current_url=next_url,
                api_base_url=self.session.base_url,
            )

        if sampled_items == 0:
            return StorageEstimate(
                total_items=counts.total_count,
                image_count=counts.image_count,
                video_count=counts.video_count,
                is_exact=False,
                scope_label="Entire Cloud Library",
            )

        is_exact = (not sample_only) and (next_url is None or sampled_items >= counts.total_count)
        if not is_exact and counts.total_count > sampled_items:
            scale = counts.total_count / sampled_items
            total_orig = int(originals_sum * scale)
            total_jpegs = int(jpegs_sum * scale)
        else:
            total_orig = originals_sum
            total_jpegs = jpegs_sum

        return StorageEstimate(
            total_items=counts.total_count,
            image_count=counts.image_count,
            video_count=counts.video_count,
            originals_bytes=total_orig,
            estimated_jpegs_bytes=total_jpegs,
            is_exact=is_exact,
            scope_label="Entire Cloud Library",
        )

    def resolve_master_url(
        self,
        asset: AssetRecord,
        catalog_id: str | None = None,
    ) -> str:
        """Return the download URL for an asset's original master file."""
        cid = catalog_id or self.session.catalog_id
        payload_base = (
            asset.raw_payload.get("base")
            if isinstance(asset.raw_payload.get("base"), str)
            else (f"{self.session.base_url}/v2/catalogs/{cid}/" if cid else None)
        )
        fallback_url = (
            f"{self.session.base_url}/v2/catalogs/{cid}/assets/{asset.id}/master"
            if cid
            else None
        )
        for key in ("/rels/master", "master"):
            resolved = resolve_hal_link(
                asset.links.get(key),
                payload_base=payload_base,
                api_base_url=self.session.base_url,
            )
            if resolved:
                if fallback_url and resolved != fallback_url:
                    head_resp = self._request_with_retry("HEAD", resolved)
                    if head_resp.status_code == 200:
                        return resolved
                else:
                    return resolved
        if not fallback_url:
            raise LightroomApiError(f"Missing catalog_id for master download of {asset.id}")
        return fallback_url

    def resolve_rendition_url(
        self,
        asset: AssetRecord,
        *,
        preferred_renditions: tuple[str, ...] = ("fullsize", "2560", "2048", "1280"),
        request_fullsize_generation: bool = True,
        poll_timeout_seconds: float = 45.0,
        catalog_id: str | None = None,
    ) -> tuple[str, str]:
        """Return `(url, rendition_type)` for the best available edited JPEG rendition."""
        cid = catalog_id or self.session.catalog_id
        payload_base = (
            asset.raw_payload.get("base")
            if isinstance(asset.raw_payload.get("base"), str)
            else (f"{self.session.base_url}/v2/catalogs/{cid}/" if cid else None)
        )

        for rtype in preferred_renditions:
            # 1. Check if link is already present in asset payload and verify it isn't stale (404)
            link_key = f"/rels/rendition_type/{rtype}"
            existing = resolve_hal_link(
                asset.links.get(link_key),
                payload_base=payload_base,
                api_base_url=self.session.base_url,
            )
            if existing:
                head_existing = self._request_with_retry("HEAD", existing)
                if head_existing.status_code == 200:
                    return existing, rtype

            # 2. For fullsize / 2560, optionally trigger async generation and poll
            if (
                rtype in {"fullsize", "2560"}
                and request_fullsize_generation
                and not self._rendition_gen_forbidden
                and cid
            ):
                generated_url = self._trigger_and_poll_rendition(
                    cid,
                    asset.id,
                    rtype,
                    timeout_seconds=poll_timeout_seconds,
                )
                if generated_url:
                    return generated_url, rtype

            # 3. Direct standard rendition endpoint check for pre-generated sizes
            if rtype in {"2048", "1280", "640"} and cid:
                direct_url = (
                    f"{self.session.base_url}/v2/catalogs/{cid}/assets/{asset.id}/renditions/{rtype}"
                )
                if direct_url != existing:
                    head_resp = self._request_with_retry("HEAD", direct_url)
                    if head_resp.status_code == 200:
                        return direct_url, rtype

        raise LightroomApiError(
            f"No JPEG rendition available for asset {asset.id} ({asset.filename})."
        )

    def _trigger_and_poll_rendition(
        self,
        catalog_id: str,
        asset_id: str,
        rendition_type: str,
        *,
        timeout_seconds: float = 45.0,
    ) -> str | None:
        """Request async rendition generation (`POST`) and poll (`HEAD`) until ready."""
        post_url = f"{self.session.base_url}/v2/catalogs/{catalog_id}/assets/{asset_id}/renditions"
        target_url = f"{post_url}/{rendition_type}"

        # Fast check if already generated
        head_first = self._request_with_retry("HEAD", target_url)
        if head_first.status_code == 200:
            return target_url

        post_resp = self._request_with_retry(
            "POST",
            post_url,
            headers={"X-Generate-Renditions": rendition_type},
        )
        if post_resp.status_code == 403:
            self._rendition_gen_forbidden = True
            return None
        if post_resp.status_code in {400, 404}:
            return None
        if post_resp.status_code not in {200, 201, 202}:
            return None

        deadline = time.monotonic() + timeout_seconds
        delay = 0.75
        while time.monotonic() < deadline:
            self._sleep_interruptible(delay)
            head_resp = self._request_with_retry("HEAD", target_url)
            if head_resp.status_code == 200:
                return target_url
            if head_resp.status_code in {400, 403, 404}:
                return None
            delay = min(4.0, delay * 1.5)
        return None

    def download_file(
        self,
        url: str,
        dest_path: Path,
        *,
        progress_callback: Callable[[int], None] | None = None,
        bandwidth_limiter: BandwidthLimiter | None = None,
        cancel_event: threading.Event | None = None,
        pause_event: threading.Event | None = None,
    ) -> int:
        """Stream a binary file to a `.part` temp file and atomically rename on success."""
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        part_path = dest_path.with_name(f"{dest_path.name}.part")
        if part_path.exists():
            part_path.unlink()

        headers = self._auth_headers()
        headers["Accept"] = "*/*"

        for attempt in range(2):
            bytes_written = 0
            try:
                if part_path.exists():
                    part_path.unlink()
                with self._client.stream("GET", url, headers=headers) as resp:
                    if resp.status_code == 401:
                        raise LightroomAuthExpiredError(
                            "Lightroom session expired while downloading (401).",
                            status_code=401,
                        )
                    if resp.status_code >= 400:
                        raise LightroomApiError(
                            f"Download failed ({resp.status_code}) for {url}",
                            status_code=resp.status_code,
                        )
                    chunk_size = (
                        bandwidth_limiter.recommended_chunk_size()
                        if bandwidth_limiter is not None
                        else 131072
                    )
                    with part_path.open("wb") as handle:
                        for chunk in resp.iter_bytes(chunk_size=chunk_size):
                            if chunk:
                                if bandwidth_limiter is not None:
                                    bandwidth_limiter.consume(
                                        len(chunk),
                                        cancel_event=cancel_event,
                                        pause_event=pause_event,
                                    )
                                elif cancel_event and cancel_event.is_set():
                                    raise InterruptedError("Download cancelled.")
                                handle.write(chunk)
                                bytes_written += len(chunk)
                                if progress_callback:
                                    progress_callback(len(chunk))
                part_path.replace(dest_path)
                return bytes_written
            except httpx.TransportError:
                if part_path.exists():
                    try:
                        part_path.unlink()
                    except OSError:
                        pass
                # Re-open cleanly once if the socket timed out while paused or hit a transient drop
                if attempt == 0 and not (cancel_event and cancel_event.is_set()):
                    while pause_event and pause_event.is_set():
                        if cancel_event and cancel_event.is_set():
                            raise InterruptedError("Download cancelled.")
                        time.sleep(0.2)
                    continue
                raise
            except Exception:
                if part_path.exists():
                    try:
                        part_path.unlink()
                    except OSError:
                        pass
                raise
        raise LightroomApiError(f"Download failed after retry for {url}")
