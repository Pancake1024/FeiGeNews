"""Open the window, or run one command when started by Task Scheduler."""

from __future__ import annotations

import sys

# Imported for the packaged exe so HTTP libraries are included.
import requests  # noqa: F401
import requests_oauthlib  # noqa: F401

COMMANDS = {"next", "post", "skip", "history", "doctor", "auto", "resolve", "-h", "--help"}


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] in COMMANDS:
        from newsbot.cli import main as cli_main

        raise SystemExit(cli_main(sys.argv[1:]))
    from newsbot.gui import run_gui

    run_gui()


if __name__ == "__main__":
    main()
