"""Reconstruct nested Lightroom Folder (collection_set) and Album (collection) trees."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from .models import AlbumNode
from .utils import sanitize_path_component


def build_album_tree(
    nodes: list[AlbumNode],
) -> tuple[list[AlbumNode], dict[str, AlbumNode]]:
    """Build a sorted hierarchical tree and populate `relative_path` on every node.

    Returns `(root_nodes, nodes_by_id)`.
    """
    nodes_by_id: dict[str, AlbumNode] = {}
    for node in nodes:
        node.children = []
        nodes_by_id[node.id] = node

    roots: list[AlbumNode] = []
    for node in nodes_by_id.values():
        parent_id = node.parent_id
        if parent_id and parent_id in nodes_by_id and parent_id != node.id:
            if not _would_create_cycle(node.id, parent_id, nodes_by_id):
                nodes_by_id[parent_id].children.append(node)
                continue
        roots.append(node)

    _sort_and_assign_paths(roots, Path())
    return roots, nodes_by_id


def _would_create_cycle(
    node_id: str,
    candidate_parent_id: str,
    nodes_by_id: dict[str, AlbumNode],
) -> bool:
    visited: set[str] = {node_id}
    curr: str | None = candidate_parent_id
    while curr and curr in nodes_by_id:
        if curr in visited:
            return True
        visited.add(curr)
        curr = nodes_by_id[curr].parent_id
    return False


def _sort_and_assign_paths(siblings: list[AlbumNode], parent_path: Path) -> None:
    siblings.sort(key=lambda n: (0 if n.is_folder else 1, n.name.lower(), n.id))
    used_names: dict[str, int] = defaultdict(int)

    for node in siblings:
        base_name = sanitize_path_component(node.name, fallback="Untitled_Album")
        key = base_name.lower()
        used_names[key] += 1
        final_name = (
            base_name if used_names[key] == 1 else f"{base_name} ({used_names[key]})"
        )
        node.relative_path = parent_path / final_name
        if node.children:
            _sort_and_assign_paths(node.children, node.relative_path)


def collect_album_ids_from_selection(
    selected_ids: set[str],
    nodes_by_id: dict[str, AlbumNode],
) -> list[AlbumNode]:
    """Return ordered list of album (`collection`) nodes covered by `selected_ids`.

    If a folder (`collection_set`) is selected, all descendant albums inside it are
    included automatically unless specific child albums are already selected.
    """
    result_ids: list[str] = []
    seen: set[str] = set()

    def walk(node: AlbumNode, ancestor_selected: bool) -> None:
        is_selected = ancestor_selected or (node.id in selected_ids)
        if not node.is_folder and is_selected and node.id not in seen:
            seen.add(node.id)
            result_ids.append(node.id)
        for child in node.children:
            walk(child, is_selected and node.is_folder)

    # Walk from top-level nodes (nodes whose parent isn't in nodes_by_id)
    roots = [
        n
        for n in nodes_by_id.values()
        if not n.parent_id or n.parent_id not in nodes_by_id or n.parent_id == n.id
    ]
    roots.sort(key=lambda n: (0 if n.is_folder else 1, n.name.lower(), n.id))
    for root in roots:
        walk(root, False)

    # Fallback for any node not reached from roots
    for node_id in selected_ids:
        node = nodes_by_id.get(node_id)
        if node and not node.is_folder and node.id not in seen:
            seen.add(node.id)
            result_ids.append(node.id)

    return [nodes_by_id[aid] for aid in result_ids]
