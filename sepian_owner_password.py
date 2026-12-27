#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Set the owner password for https://ds.sepian6.com.

The password is saved in ~/sepian_server_mount/web_password (mode 0600).
The running Sepian web server reads this file on start, so restart it after
changing the password:

    ./venv/bin/python sepian_owner_password.py
    systemctl --user restart sepian-web.service
"""

import getpass
import os
import sys
from pathlib import Path

PASSWORD_FILE = Path(os.path.expanduser("~/sepian_server_mount/web_password"))
MIN_LENGTH = 8


def main():
    first = getpass.getpass("New owner password (at least %d characters): "
                            % MIN_LENGTH)
    if len(first) < MIN_LENGTH:
        print("Too short. Use at least %d characters." % MIN_LENGTH)
        return 1
    second = getpass.getpass("Type it again: ")
    if first != second:
        print("The two passwords do not match.")
        return 1
    PASSWORD_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PASSWORD_FILE.with_suffix(".tmp")
    tmp.write_text(first + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, PASSWORD_FILE)
    print("Owner password saved to %s" % PASSWORD_FILE)
    print("Restart the web server: systemctl --user restart sepian-web.service")
    return 0


if __name__ == "__main__":
    sys.exit(main())
