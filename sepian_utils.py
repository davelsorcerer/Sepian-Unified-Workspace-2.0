# -*- coding: utf-8 -*-
import os
import sys
import socket
import subprocess
import time
from urllib.parse import urlparse
from sepian_config import XENON_URL

def install_alsa_silencer():
    """Install the ALSA error handler to silence noise in the console."""
    try:
        from ctypes import CFUNCTYPE, c_char_p, c_int, cdll
        ERROR_HANDLER_FUNC = CFUNCTYPE(None, c_char_p, c_int, c_char_p, c_int, c_char_p)
        c_error_handler = ERROR_HANDLER_FUNC(lambda *a: None)
        asound = cdll.LoadLibrary("libasound.so.2")
        asound.snd_lib_error_set_handler(c_error_handler)
        return True
    except Exception as e:
        print(f"[Sepian] ALSA silencer install failed (non-fatal): {e}")
        return False

def ensure_local_xenon():
    """Start the bundled Xenon relay when the configured endpoint is local."""
    parsed = urlparse(XENON_URL)
    if parsed.hostname not in ("127.0.0.1", "localhost"):
        return
    port = parsed.port or 8085
    with socket.socket() as probe:
        probe.settimeout(0.2)
        if probe.connect_ex((parsed.hostname, port)) == 0:
            return

    workspace = os.path.dirname(os.path.abspath(__file__))
    log_path = os.path.join(workspace, "xenon_server_user.log")
    log = open(log_path, "a", encoding="utf-8")
    try:
        subprocess.Popen(
            [sys.executable, "xenon_server/server.py"],
            cwd=workspace,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    except Exception:
        log.close()
        raise
    for _ in range(20):
        time.sleep(0.1)
        with socket.socket() as probe:
            probe.settimeout(0.2)
            if probe.connect_ex((parsed.hostname, port)) == 0:
                return
