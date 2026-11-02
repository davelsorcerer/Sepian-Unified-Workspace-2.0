#!/bin/sh
# Launch the Sepian web interface (defaults to loopback; pass --host for LAN).
#
# Same interpreter discovery as the GUI launcher. aiohttp is imported by the
# server itself, so check for it and explain the fix rather than emitting a
# bare traceback.
APP=/usr/share/sepian
PY=""

if [ -n "${SEPIAN_PYTHON:-}" ]; then
    PY="$SEPIAN_PYTHON"
else
    for candidate in "$HOME/.local/share/sepian/venv/bin/python" \
                     /opt/sepian/venv/bin/python; do
        if [ -x "$candidate" ]; then
            PY="$candidate"
            break
        fi
    done
fi
[ -n "$PY" ] || PY=python3

if ! "$PY" -c 'import aiohttp' >/dev/null 2>&1; then
    printf '%s\n' \
        "sepian-web: $PY cannot import aiohttp." \
        "  python3 -m venv ~/.local/share/sepian/venv" \
        "  ~/.local/share/sepian/venv/bin/pip install -r /usr/share/sepian/requirements.txt" >&2
    exit 1
fi

cd "$APP" || exit 1
exec "$PY" "$APP/sepian_web.py" "$@"
