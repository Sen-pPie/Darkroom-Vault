"""Tests for nested Lightroom Folder/Album tree reconstruction."""

from pathlib import Path

from dark_room_vault.models import AlbumNode
from dark_room_vault.tree_builder import (
    build_album_tree,
    collect_album_ids_from_selection,
)


def test_build_nested_tree_and_relative_paths() -> None:
    nodes = [
        AlbumNode(id="f_travel", name="Travel", subtype="collection_set"),
        AlbumNode(
            id="f_japan",
            name="Japan 2026",
            subtype="collection_set",
            parent_id="f_travel",
        ),
        AlbumNode(
            id="a_kyoto",
            name="Kyoto",
            subtype="collection",
            parent_id="f_japan",
        ),
        AlbumNode(
            id="a_tokyo",
            name="Tokyo",
            subtype="collection",
            parent_id="f_japan",
        ),
        AlbumNode(id="a_portraits", name="Portraits", subtype="collection"),
    ]

    roots, by_id = build_album_tree(nodes)

    assert [r.id for r in roots] == ["f_travel", "a_portraits"]
    assert by_id["a_kyoto"].relative_path == Path("Travel") / "Japan 2026" / "Kyoto"
    assert by_id["a_tokyo"].relative_path == Path("Travel") / "Japan 2026" / "Tokyo"
    assert by_id["a_portraits"].relative_path == Path("Portraits")

    selected = collect_album_ids_from_selection({"f_travel"}, by_id)
    assert [a.id for a in selected] == ["a_kyoto", "a_tokyo"]


def test_sibling_name_collision_and_cycle_guard() -> None:
    nodes = [
        AlbumNode(id="a1", name="Favorites", subtype="collection"),
        AlbumNode(id="a2", name="Favorites", subtype="collection"),
        AlbumNode(id="c1", name="LoopA", subtype="collection_set", parent_id="c2"),
        AlbumNode(id="c2", name="LoopB", subtype="collection_set", parent_id="c1"),
    ]
    roots, by_id = build_album_tree(nodes)
    rel_paths = {by_id["a1"].relative_path, by_id["a2"].relative_path}
    assert rel_paths == {Path("Favorites"), Path("Favorites (2)")}
    assert len(roots) >= 3  # cycle broken cleanly without infinite recursion
