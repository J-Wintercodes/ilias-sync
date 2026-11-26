"""Entry point for the standalone macOS and Windows applications."""

from __future__ import annotations

import os
import sys

from ilias_sync.bootstrap import ensure_initial_config
from ilias_sync.utils import get_app_paths


def _restore_subprocess_stdio() -> None:
    """Reconnect pipes when the windowless app invokes itself as a CLI helper."""

    if sys.stdout is None:
        try:
            sys.stdout = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8", errors="replace")
        except OSError:
            pass
    elif hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    if sys.stderr is None:
        try:
            sys.stderr = os.fdopen(os.dup(2), "w", buffering=1, encoding="utf-8", errors="replace")
        except OSError:
            pass
    elif hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main() -> None:
    if len(sys.argv) == 1:
        config_path = get_app_paths().root / "config.yaml"
        first_launch = ensure_initial_config(config_path)
        desktop_command = "windows-ui" if sys.platform == "win32" else "menubar"
        sys.argv.extend(["--config", str(config_path), desktop_command])
        if first_launch:
            sys.argv.append("--welcome")
    else:
        _restore_subprocess_stdio()

    from ilias_sync.cli import main as cli_main

    cli_main()


if __name__ == "__main__":
    main()
