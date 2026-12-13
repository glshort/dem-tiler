#!/bin/sh
# Double-click to start the app (macOS; on Linux, if the file manager runs scripts).
cd "$(dirname "$0")" || exit 1
if ! .venv/bin/python -c "import PySide6" 2>/dev/null; then
    echo 'The Python environment of this folder is missing or incomplete. See "Setup" in README.md.'
    printf 'Press Enter to close. '
    read -r _
    exit 1
fi
exec .venv/bin/python -m tiler.ui "$@"
