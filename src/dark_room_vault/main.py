"""Entrypoint for Dark Room Vault."""

from __future__ import annotations

import multiprocessing
import sys

from dark_room_vault.gui import run_gui


def main() -> int:
    """Start the Dark Room Vault desktop application."""
    multiprocessing.freeze_support()
    return run_gui()


if __name__ == "__main__":
    sys.exit(main())
