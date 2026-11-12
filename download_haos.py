import urllib.request
import sys

url = "https://github.com/home-assistant/operating-system/releases/download/18.4/haos_generic-x86-64-18.4.img.xz"
output_file = "haos_generic-x86-64-18.4.img.xz"

with open("download.log", "w") as log:
    log.write(f"Starting download of {url}\n")
    log.flush()
    try:
        req = urllib.request.urlopen(url)
        total_size = int(req.headers.get('Content-Length', 0))
        downloaded = 0
        block_size = 8192
        
        with open(output_file, 'wb') as f:
            while True:
                chunk = req.read(block_size)
                if not chunk:
                    break
                f.write(chunk)
                downloaded += len(chunk)
        log.write(f"Download complete: {output_file} ({downloaded} bytes)\n")
    except Exception as e:
        log.write(f"Error downloading: {e}\n")
        sys.exit(1)
