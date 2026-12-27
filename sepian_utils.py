# -*- coding: utf-8 -*-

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
