#!/bin/sh
# Launch the Sepian GUI.
#
# The application code lives in /usr/share/sepian (read-only). Its Python
# libraries are not packaged for Debian, so they come from a virtualenv:
# $SEPIAN_PYTHON wins, then ~/.local/share/sepian/venv, then /opt/sepian/venv,
# then the system python3.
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

if ! "$PY" -c 'import tkinter' >/dev/null 2>&1; then
    printf '%s\n' \
        "sepian: $PY cannot import tkinter." \
        "  Install python3-tk, or set SEPIAN_PYTHON to an interpreter that has it." >&2
    exit 1
fi

cd "$APP" || exit 1
exec "$PY" "$APP/sepianai.py" "$@"
