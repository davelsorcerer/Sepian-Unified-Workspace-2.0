import urllib.request
import sys

url = "https://github.com/home-assistant/operating-system/releases/download/18.4/haos_generic-x86-64-18.4.img.xz"
output_file = "haos_generic-x86-64-18.4.img.xz"

print(f"Downloading {url}...")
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
            if total_size:
                percent = (downloaded / total_size) * 100
                sys.stdout.write(f"\rDownloaded: {downloaded}/{total_size} bytes ({percent:.2f}%)")
                sys.stdout.flush()
            else:
                sys.stdout.write(f"\rDownloaded: {downloaded} bytes")
                sys.stdout.flush()
    print(f"\nDownload complete: {output_file}")
except Exception as e:
    print(f"\nError downloading: {e}", file=sys.stderr)
    sys.exit(1)
