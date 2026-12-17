"""End-to-end mocked tests for LightroomClient, SyncPlan, ManifestStore, SyncRunner, and GUI."""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest

from dark_room_vault.api_client import LightroomAuthExpiredError, LightroomClient
from dark_room_vault.models import AuthSession, SyncConfig
from dark_room_vault.sync_engine import (
    MANIFEST_FILENAME,
    ManifestStore,
    SyncRunner,
    build_sync_plan,
)
from dark_room_vault.tree_builder import build_album_tree


def _xssi(payload: dict) -> bytes:
    return ("while (1) {}\n" + json.dumps(payload)).encode("utf-8")


def _make_mock_transport(
    *,
    expired: bool = False,
    allow_fullsize_gen: bool = True,
) -> httpx.MockTransport:
    generated_fullsize: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        if expired:
            return httpx.Response(401, json={"error": "unauthorized"})

        path = request.url.path
        query = request.url.query.decode("utf-8")

        if path == "/v2/catalogs":
            return httpx.Response(200, content=_xssi({"id": "cat-123"}))

        if path == "/v2/catalogs/cat-123/albums":
            if "start=2" in query:
                return httpx.Response(
                    200,
                    content=_xssi(
                        {
                            "resources": [
                                {
                                    "id": "alb-kyoto",
                                    "subtype": "collection",
                                    "payload": {
                                        "name": "Kyoto",
                                        "parent": {"id": "fld-japan"},
                                    },
                                }
                            ],
                            "links": {},
                        }
                    ),
                )
            return httpx.Response(
                200,
                content=_xssi(
                    {
                        "base": "https://photos.adobe.io/v2/catalogs/cat-123/",
                        "resources": [
                            {
                                "id": "fld-japan",
                                "subtype": "collection_set",
                                "payload": {"name": "Japan"},
                            }
                        ],
                        "links": {"next": {"href": "albums?start=2"}},
                    }
                ),
            )

        if path == "/v2/catalogs/cat-123/albums/alb-kyoto/assets":
            return httpx.Response(
                200,
                content=_xssi(
                    {
                        "resources": [
                            {
                                "id": "aa-1",
                                "asset": {
                                    "id": "asset-raw-1",
                                    "subtype": "image",
                                    "payload": {
                                        "importSource": {
                                            "fileName": "IMG_1001.CR3",
                                            "fileFormat": "cr3",
                                            "fileSize": 11,
                                        },
                                        "develop": {"Exposure2012": 0.45},
                                    },
                                    "links": {
                                        "/rels/master": {
                                            "href": "/v2/catalogs/cat-123/assets/asset-raw-1/master"
                                        },
                                        "/rels/rendition_type/2048": {
                                            "href": "/v2/catalogs/cat-123/assets/asset-raw-1/renditions/2048"
                                        },
                                    },
                                },
                            },
                            {
                                "id": "aa-2",
                                "asset": {
                                    "id": "asset-jpg-2",
                                    "subtype": "image",
                                    "payload": {
                                        "importSource": {
                                            "fileName": "PHONE_002.HEIC",
                                            "fileFormat": "heic",
                                            "fileSize": 10,
                                        },
                                        "develop": {"Contrast2012": 10},
                                    },
                                    "links": {
                                        "/rels/master": {
                                            "href": "/v2/catalogs/cat-123/assets/asset-jpg-2/master"
                                        },
                                        "/rels/rendition_type/2048": {
                                            "href": "/v2/catalogs/cat-123/assets/asset-jpg-2/renditions/2048"
                                        },
                                    },
                                },
                            },
                        ]
                    }
                ),
            )

        if path == "/v2/catalogs/cat-123/assets":
            return httpx.Response(
                200,
                content=_xssi(
                    {
                        "resources": [
                            {
                                "id": "asset-raw-1",
                                "subtype": "image",
                                "payload": {
                                    "importSource": {"fileName": "IMG_1001.CR3", "fileFormat": "cr3"}
                                },
                            },
                            {
                                "id": "asset-unsorted-3",
                                "subtype": "image",
                                "payload": {
                                    "importSource": {"fileName": "ORPHAN.NEF", "fileFormat": "nef"}
                                },
                            },
                        ]
                    }
                ),
            )

        # Async rendition generation for fullsize
        if path.endswith("/renditions") and request.method == "POST":
            aid = path.split("/")[-2]
            if not allow_fullsize_gen:
                return httpx.Response(403, json={"error": "forbidden"})
            generated_fullsize.add(aid)
            return httpx.Response(202)

        if path.endswith("/renditions/fullsize"):
            aid = path.split("/")[-3]
            if request.method == "HEAD":
                return httpx.Response(200 if aid in generated_fullsize else 404)
            return httpx.Response(200, content=b"FULLSIZE_JPEG_DATA")

        if path.endswith("/renditions/2048"):
            if request.method == "HEAD":
                return httpx.Response(200)
            return httpx.Response(200, content=b"2048_JPEG_DATA")

        if path.endswith("/master"):
            aid = path.split("/")[-2]
            return httpx.Response(200, content=f"MASTER_BYTES_{aid}".encode("utf-8"))

        return httpx.Response(404, json={"error": f"Unhandled {request.method} {path}"})

    return httpx.MockTransport(handler)


def test_full_plan_and_sync_organizes_raw_and_jpeg_edits(tmp_path: Path) -> None:
    session = AuthSession(access_token="tok-abc", api_key="key-xyz")
    transport = _make_mock_transport(allow_fullsize_gen=True)
    dest = tmp_path / "SSD_Backup"

    with LightroomClient(session, transport=transport) as client:
        verified = client.verify_and_fill_catalog()
        assert verified.catalog_id == "cat-123"
        nodes = client.list_albums()
        _, by_id = build_album_tree(nodes)

        config = SyncConfig(
            destination_dir=dest,
            selected_album_ids={"fld-japan"},
            include_unsorted=True,
            save_metadata_json=True,
            max_workers=2,
        )
        manifest = ManifestStore(dest / MANIFEST_FILENAME)
        try:
            plan = build_sync_plan(client, by_id, config, manifest=manifest)
            assert plan.album_count == 2  # Kyoto + Unsorted
            assert plan.raw_count == 2  # IMG_1001.CR3 + ORPHAN.NEF
            assert plan.other_original_count == 1  # PHONE_002.HEIC
            assert plan.jpeg_edit_count == 3

            runner = SyncRunner(
                verified,
                config,
                client_factory=lambda s: LightroomClient(s, transport=transport),
            )
            stats = runner.run(plan, manifest=manifest)
            assert stats.failed == 0
            assert stats.downloaded == 6

            kyoto_dir = dest / "Japan" / "Kyoto"
            assert (kyoto_dir / "RAW" / "IMG_1001.CR3").read_bytes() == b"MASTER_BYTES_asset-raw-1"
            assert (kyoto_dir / "Originals_NonRAW" / "PHONE_002.HEIC").read_bytes() == b"MASTER_BYTES_asset-jpg-2"
            assert (kyoto_dir / "JPEG_Edits" / "IMG_1001.jpg").read_bytes() == b"FULLSIZE_JPEG_DATA"
            assert (kyoto_dir / "JPEG_Edits" / "PHONE_002.jpg").read_bytes() == b"FULLSIZE_JPEG_DATA"
            assert (kyoto_dir / "Metadata" / "IMG_1001_asset-.json").exists()

            unsorted_dir = dest / "Unsorted_No_Album"
            assert (unsorted_dir / "RAW" / "ORPHAN.NEF").read_bytes() == b"MASTER_BYTES_asset-unsorted-3"

            # Re-run planning and verify all 6 files are marked already synced for instant resume
            plan_resume = build_sync_plan(client, by_id, config, manifest=manifest)
            assert plan_resume.already_synced_count == 6
            stats_resume = runner.run(plan_resume, manifest=manifest)
            assert stats_resume.skipped == 6
            assert stats_resume.downloaded == 0
        finally:
            manifest.close()


def test_rendition_fallback_when_fullsize_forbidden(tmp_path: Path) -> None:
    session = AuthSession(access_token="tok-abc", api_key="key-xyz")
    transport = _make_mock_transport(allow_fullsize_gen=False)
    dest = tmp_path / "SSD_Fallback"

    with LightroomClient(session, transport=transport) as client:
        client.verify_and_fill_catalog()
        nodes = client.list_albums()
        _, by_id = build_album_tree(nodes)

        config = SyncConfig(destination_dir=dest, selected_album_ids={"alb-kyoto"})
        plan = build_sync_plan(client, by_id, config)
        runner = SyncRunner(
            session,
            config,
            client_factory=lambda s: LightroomClient(s, transport=transport),
        )
        stats = runner.run(plan)
        assert stats.failed == 0
        assert (dest / "Japan" / "Kyoto" / "JPEG_Edits" / "IMG_1001.jpg").read_bytes() == b"2048_JPEG_DATA"
        assert client._rendition_gen_forbidden is False  # runner creates its own client


def test_client_caches_fullsize_403_and_resolves_relative_master_links() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/renditions") and request.method == "POST":
            return httpx.Response(403, json={"code": 4300})
        if request.url.path.endswith("/renditions/fullsize"):
            return httpx.Response(404)
        if request.url.path.endswith("/renditions/2048"):
            return httpx.Response(200)
        return httpx.Response(404)

    session = AuthSession(access_token="tok", api_key="LightroomMobileWeb1", catalog_id="cat-1")
    with LightroomClient(session, transport=httpx.MockTransport(handler)) as client:
        from dark_room_vault.models import AssetRecord

        asset = AssetRecord(
            id="a1",
            filename="IMG_1.CR3",
            is_raw=True,
            links={
                "/rels/master": {"href": "assets/a1/master"},
                "/rels/rendition_type/2048": {"href": "assets/a1/renditions/2048"},
            },
        )
        assert client.resolve_master_url(asset) == "https://photos.adobe.io/v2/catalogs/cat-1/assets/a1/master"
        url1, rtype1 = client.resolve_rendition_url(asset)
        assert rtype1 == "2048"
        assert url1 == "https://photos.adobe.io/v2/catalogs/cat-1/assets/a1/renditions/2048"
        assert client._rendition_gen_forbidden is True
        post_count_after_first = sum(1 for m, p in calls if m == "POST")
        # Second call skips POST /renditions completely
        client.resolve_rendition_url(asset)
        assert sum(1 for m, p in calls if m == "POST") == post_count_after_first


def test_estimate_catalog_storage_sampled_and_exact() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        query = request.url.query.decode("utf-8")
        if path == "/v2/catalogs/cat-99/assets/count":
            return httpx.Response(
                200,
                content=_xssi(
                    {"total_count": 4, "subtype_counts": {"image": 3, "video": 1}}
                ),
            )
        if path == "/v2/catalogs/cat-99/assets":
            if "page=2" in query:
                return httpx.Response(
                    200,
                    content=_xssi(
                        {
                            "resources": [
                                {
                                    "id": "a3",
                                    "subtype": "image",
                                    "payload": {"importSource": {"fileName": "3.CR3", "fileSize": 30_000_000}},
                                },
                                {
                                    "id": "a4",
                                    "subtype": "video",
                                    "payload": {"importSource": {"fileName": "4.MP4", "fileSize": 50_000_000}},
                                },
                            ],
                            "links": {},
                        }
                    ),
                )
            return httpx.Response(
                200,
                content=_xssi(
                    {
                        "base": "https://photos.adobe.io/v2/catalogs/cat-99/",
                        "resources": [
                            {
                                "id": "a1",
                                "subtype": "image",
                                "payload": {"importSource": {"fileName": "1.CR3", "fileSize": 20_000_000}},
                            },
                            {
                                "id": "a2",
                                "subtype": "image",
                                "payload": {"importSource": {"fileName": "2.CR3", "fileSize": 20_000_000}},
                            },
                        ],
                        "links": {"next": {"href": "assets?page=2"}},
                    }
                ),
            )
        return httpx.Response(404)

    session = AuthSession(access_token="tok", api_key="LightroomMobileWeb1", catalog_id="cat-99")
    with LightroomClient(session, transport=httpx.MockTransport(handler)) as client:
        sampled = client.estimate_catalog_storage(sample_only=True)
        assert sampled.total_items == 4
        assert sampled.image_count == 3
        assert sampled.video_count == 1
        assert sampled.is_exact is False
        assert sampled.originals_bytes == 80_000_000

        exact = client.estimate_catalog_storage(sample_only=False)
        assert exact.is_exact is True
        assert exact.originals_bytes == 120_000_000
        assert exact.recommended_bytes() > 120_000_000


def test_gui_storage_recommendation_warns_when_drive_too_small(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from dark_room_vault.gui import DarkRoomVaultWindow
    from dark_room_vault.models import StorageEstimate

    _ = QApplication.instance() or QApplication([])
    win = DarkRoomVaultWindow(settings_path=tmp_path / "settings.json")
    win.cloud_estimate = StorageEstimate(
        total_items=40000,
        image_count=39500,
        video_count=500,
        originals_bytes=1_000_000_000_000,
        estimated_jpegs_bytes=80_000_000_000,
        is_exact=True,
    )
    win._current_drive_free_bytes = 250_000_000_000
    win._update_storage_recommendation()
    text_small = win.storage_rec_lbl.text()
    assert "40,000 total" in text_small
    assert "Need ~" in text_small

    win._current_drive_free_bytes = 2_000_000_000_000
    win._update_storage_recommendation()
    text_ok = win.storage_rec_lbl.text()
    assert "Enough free space" in text_ok
    win.close()


def test_stack_entries_are_expanded_without_404_on_stack_container() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v2/catalogs/cat-1/albums/alb-1/assets":
            return httpx.Response(
                200,
                content=_xssi(
                    {
                        "resources": [
                            {
                                "id": "aa-stack",
                                "asset": {"id": "stk-1", "subtype": "stack"},
                            }
                        ]
                    }
                ),
            )
        if path == "/v2/catalogs/cat-1/stacks/stk-1/assets":
            return httpx.Response(
                200,
                content=_xssi(
                    {
                        "resources": [
                            {
                                "id": "sa-1",
                                "asset": {
                                    "id": "img-1",
                                    "subtype": "image",
                                    "payload": {
                                        "importSource": {"fileName": "STACKED.DNG", "fileFormat": "dng"}
                                    },
                                },
                            }
                        ]
                    }
                ),
            )
        return httpx.Response(404)

    session = AuthSession(access_token="tok", api_key="LightroomMobileWeb1", catalog_id="cat-1")
    with LightroomClient(session, transport=httpx.MockTransport(handler)) as client:
        assets = client.list_album_assets("alb-1")
        assert [a.id for a in assets] == ["img-1"]
        assert assets[0].filename == "STACKED.DNG"


def test_stale_fullsize_link_404_falls_back_to_2048() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/renditions/stale-fs"):
            return httpx.Response(404)
        if path.endswith("/renditions") and request.method == "POST":
            return httpx.Response(403, json={"code": 4300})
        if path.endswith("/renditions/fullsize"):
            return httpx.Response(404)
        if path.endswith("/renditions/valid-2048"):
            return httpx.Response(200)
        return httpx.Response(404)

    from dark_room_vault.models import AssetRecord

    session = AuthSession(access_token="tok", api_key="LightroomMobileWeb1", catalog_id="cat-1")
    with LightroomClient(session, transport=httpx.MockTransport(handler)) as client:
        asset = AssetRecord(
            id="img-2",
            filename="EDIT.DNG",
            is_raw=True,
            links={
                "/rels/rendition_type/fullsize": {"href": "assets/img-2/renditions/stale-fs"},
                "/rels/rendition_type/2048": {"href": "assets/img-2/renditions/valid-2048"},
            },
        )
        url, rtype = client.resolve_rendition_url(asset)
        assert rtype == "2048"
        assert url.endswith("/renditions/valid-2048")


def test_creature_widget_state_transitions_and_paint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from dark_room_vault.creature_widget import SyncCreatureWidget

    _ = QApplication.instance() or QApplication([])
    w = SyncCreatureWidget()
    w.resize(600, 80)

    w.start_sync()
    assert w._state == "to_cloud"
    w.notify_downloading("raw", "Kyoto")
    assert w._current_album == "Kyoto"

    # Run ticks until creature reaches cloud pickup
    for _ in range(20):
        w._on_tick()
    assert w._state == "grabbing"

    # Full file finishes -> creature carries it to bookshelf
    w.notify_item_downloaded("raw", "Kyoto")
    assert w._state == "to_shelf"
    assert w._total_shelved == 1
    assert w._carrying_role == "raw"

    for _ in range(25):
        w._on_tick()
    assert w._state in {"shelving", "to_cloud"}

    # Pause & resume
    w.set_paused(True)
    assert w._state == "paused"
    w.set_paused(False)
    assert w._state == "to_cloud"

    # Finish cleanly -> celebrating
    w.finish_sync(cancelled=False)
    assert w._state == "celebrating"

    # Trigger paint path offscreen without errors
    pixmap = w.grab()
    assert pixmap.width() == 600
    w.close()


def test_expired_token_raises_auth_error() -> None:
    session = AuthSession(access_token="expired", api_key="key-xyz")
    transport = _make_mock_transport(expired=True)
    with LightroomClient(session, transport=transport) as client:
        with pytest.raises(LightroomAuthExpiredError):
            client.verify_and_fill_catalog()


def test_gui_window_instantiates_offscreen(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from dark_room_vault.gui import DarkRoomVaultWindow

    app = QApplication.instance() or QApplication([])
    _ = app
    win = DarkRoomVaultWindow(settings_path=tmp_path / "settings.json")
    assert win.windowTitle() == "Dark Room Vault (Alpha 2.0)"
    assert win.minimumSize().width() <= 720
    assert win.minimumSizeHint().width() <= 1100
    assert win.minimumSizeHint().height() <= 600
    assert win.footer_lbl.text() == "Made with love by Sen Yugen"
    assert win.changelog_btn.text() == "Changelog"
    dlg = win._build_changelog_dialog()
    from PySide6.QtWidgets import QTextBrowser
    browser = dlg.findChild(QTextBrowser)
    assert browser is not None
    plain = browser.toPlainText()
    assert "Alpha 2.0" in plain
    assert "Alpha 1.0" in plain
    assert "Build 0.1" in plain
    dlg.close()
    win.close()


def test_bandwidth_limiter_throttles_and_updates_live() -> None:
    import time
    from dark_room_vault.rate_limiter import BandwidthLimiter

    limiter = BandwidthLimiter(0.0)
    t0 = time.monotonic()
    limiter.consume(200_000)
    assert (time.monotonic() - t0) < 0.1

    # 4 Mbps = 500 KB/s; initial burst is 125 KB, so consuming 3x 100 KB = 300 KB
    # should wait >= 0.25s
    limiter.set_limit_mbps(4.0)
    assert limiter.get_limit_mbps() == 4.0
    t1 = time.monotonic()
    for _ in range(3):
        limiter.consume(100_000)
    elapsed = time.monotonic() - t1
    assert elapsed >= 0.20


def test_creature_energy_drink_and_chill_drops_and_settings_persistence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from dark_room_vault.gui import DarkRoomVaultWindow

    _ = QApplication.instance() or QApplication([])
    settings_file = tmp_path / "settings.json"
    win = DarkRoomVaultWindow(settings_path=settings_file)

    # Set custom destination and click Slow Down -> drops chill mug
    custom_dest = str(tmp_path / "My_SSD_Photos")
    win.dest_edit.setText(custom_dest)
    win.slow_down_btn.click()
    assert win.speed_spin.value() == 100
    assert win.creature_widget._drop_kind == "chill"
    assert win.creature_widget.grab().width() > 0

    # Click Speed Up -> raises cap and drops energy drink
    win.speed_up_btn.click()
    assert win.speed_spin.value() == 200
    assert win.creature_widget._drop_kind == "energy"
    assert win.creature_widget.grab().width() > 0
    win.close()

    # Reopen window and confirm destination + speed limit were remembered
    win2 = DarkRoomVaultWindow(settings_path=settings_file)
    assert win2.dest_edit.text() == custom_dest
    assert win2.speed_spin.value() == 200
    win2.close()


def test_worker_desk_widget_reflects_active_worker_count_and_paints(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from dark_room_vault.gui import DarkRoomVaultWindow

    _ = QApplication.instance() or QApplication([])
    settings_file = tmp_path / "settings.json"
    win = DarkRoomVaultWindow(settings_path=settings_file)
    assert win.workers_spin.maximum() == 8
    assert win.worker_desk_widget._active_workers == 3

    win.workers_spin.setValue(6)
    assert win.worker_desk_widget._active_workers == 6
    win.worker_desk_widget.set_syncing(True)
    win.worker_desk_widget._on_tick()
    assert win.worker_desk_widget.grab().width() >= 300
    win.worker_desk_widget.set_paused(True)
    assert win.worker_desk_widget.grab().width() >= 300
    win.close()

    win2 = DarkRoomVaultWindow(settings_path=settings_file)
    assert win2.workers_spin.value() == 6
    assert win2.worker_desk_widget._active_workers == 6
    win2.close()


def test_fox_scouts_back_and_forth_with_magnifying_glass_when_scanning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from dark_room_vault.creature_widget import SyncCreatureWidget

    _ = QApplication.instance() or QApplication([])
    w = SyncCreatureWidget()
    w.resize(600, 80)

    w.start_scanning("Scanning albums...")
    assert w._state == "scanning"
    positions = []
    directions = set()
    for _ in range(120):
        w._on_tick()
        positions.append(w._pos_t)
        directions.add(w._facing)
    assert min(positions) <= 0.10
    assert max(positions) >= 0.90
    assert directions == {-1, 1}
    assert w.grab().width() == 600

    w.stop_scanning()
    assert w._state == "idle"
    w.close()


def test_unsorted_excludes_assets_from_unchecked_albums(tmp_path: Path) -> None:
    from dark_room_vault.models import AlbumNode, AssetRecord

    class FakeClient:
        def list_album_assets(self, aid: str) -> list[AssetRecord]:
            if aid == "alb-selected":
                return [AssetRecord(id="a1", filename="selected.jpg")]
            if aid == "alb-unchecked":
                return [AssetRecord(id="a2", filename="in_other_album.jpg")]
            return []

        def list_all_assets(self) -> list[AssetRecord]:
            return [
                AssetRecord(id="a1", filename="selected.jpg"),
                AssetRecord(id="a2", filename="in_other_album.jpg"),
                AssetRecord(id="a3", filename="true_unsorted.jpg"),
            ]

    nodes_by_id = {
        "alb-selected": AlbumNode(id="alb-selected", name="Selected", subtype="collection", relative_path=Path("Selected")),
        "alb-unchecked": AlbumNode(id="alb-unchecked", name="Unchecked", subtype="collection", relative_path=Path("Unchecked")),
    }
    cfg = SyncConfig(destination_dir=tmp_path, selected_album_ids={"alb-selected"}, include_unsorted=True)
    plan = build_sync_plan(FakeClient(), nodes_by_id, cfg)  # type: ignore[arg-type]
    unsorted_ids = {t.asset.id for t in plan.tasks if t.album_id == "__unsorted__"}
    assert unsorted_ids == {"a3"}


def test_gui_resilience_dry_run_cancel_and_full_settings_persistence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import json
    import threading
    from PySide6.QtWidgets import QApplication
    from dark_room_vault.gui import DarkRoomVaultWindow, PlanWorker
    from dark_room_vault.models import AlbumNode, AssetRecord, DownloadTask, SyncPlan, SyncStats

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _ = QApplication.instance() or QApplication([])

    # 1. Corrupted settings should fall back gracefully
    bad_settings = tmp_path / "bad.json"
    bad_settings.write_text(json.dumps({"max_download_mbps": "bad", "max_workers": "nope"}), encoding="utf-8")
    win_bad = DarkRoomVaultWindow(settings_path=bad_settings)
    assert win_bad.speed_spin.value() == 0
    assert win_bad.workers_spin.value() == 3
    win_bad.close()

    # 2. Organization checkboxes & subfolder names persist across restarts
    settings_file = tmp_path / "prefs.json"
    win = DarkRoomVaultWindow(settings_path=settings_file)
    win.raw_dir_edit.setText("Camera_RAW")
    win.metadata_chk.setChecked(True)
    win.include_unsorted_chk.setChecked(True)
    win.close()

    win2 = DarkRoomVaultWindow(settings_path=settings_file)
    assert win2.raw_dir_edit.text() == "Camera_RAW"
    assert win2.metadata_chk.isChecked() is True
    assert win2.include_unsorted_chk.isChecked() is True

    # 3. _on_sync_finished clears last_plan and _render_plan_during_sync preserves pause state
    monkeypatch.setattr("PySide6.QtWidgets.QMessageBox.information", lambda *a, **kw: None)
    win2._pause_event.set()
    win2._render_plan_during_sync(SyncPlan(tasks=[]))
    assert win2.creature_widget._state == "paused"
    win2._pause_event.clear()

    win2.last_plan = SyncPlan(
        tasks=[DownloadTask(asset=AssetRecord(id="x", filename="x.jpg"), album_id="a", album_rel_path=Path("a"), role="other_original", target_path=tmp_path / "x.jpg")]
    )
    win2._on_sync_finished(SyncStats(total=1, completed=1, downloaded=1))
    assert win2.last_plan is None

    # 4. Cancelled PlanWorker emits cancelled (not failed) and creates no manifest on dry run
    dry_dest = tmp_path / "NeverCreatedDryRun"
    ev = threading.Event()
    ev.set()
    pw = PlanWorker(
        AuthSession(access_token="t", api_key="k", catalog_id="c"),
        {"a": AlbumNode(id="a", name="A", subtype="collection", relative_path=Path("A"))},
        SyncConfig(destination_dir=dry_dest, selected_album_ids={"a"}),
        ev,
    )
    cancelled_msgs: list[str] = []
    failed_msgs: list[str] = []
    pw.cancelled.connect(cancelled_msgs.append)
    pw.failed.connect(failed_msgs.append)
    pw.run()
    assert len(cancelled_msgs) == 1
    assert failed_msgs == []
    assert not (dry_dest / MANIFEST_FILENAME).exists()
    win2.close()
