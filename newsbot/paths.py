from __future__ import annotations

import sys
from pathlib import Path


def app_dir() -> Path:
    """Folder that holds the user's config and history.

    A packaged exe keeps those files beside the exe. A source checkout keeps
    them in the project root.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent
