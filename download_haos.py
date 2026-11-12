import urllib.request
import sys
import os

url = "https://github.com/home-assistant/operating-system/releases/download/18.4/haos_generic-x86-64-18.4.img.xz"
output_file = "haos_generic-x86-64-18.4.img.xz"

existing_size = os.path.getsize(output_file) if os.path.exists(output_file) else 0

headers = {}
if existing_size > 0:
    headers['Range'] = f'bytes={existing_size}-'

with open("download.log", "a") as log:
    log.write(f"Resuming download of {url} from byte {existing_size}\n")
    log.flush()
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req) as resp:
            mode = 'ab' if existing_size > 0 else 'wb'
            with open(output_file, mode) as f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
        log.write(f"Download chunk complete or fully downloaded.\n")
    except Exception as e:
        log.write(f"Error downloading: {e}\n")
        sys.exit(1)
