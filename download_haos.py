import urllib.request

url = "https://github.com/home-assistant/operating-system/releases/download/18.4/haos_generic-x86-64-18.4.img.xz"
print(f"Downloading {url}...")
req = urllib.request.Request(url, headers={"User-Agent": "Sepian"})
try:
    # timeout=60 to give it time over slower connections
    with urllib.request.urlopen(req, timeout=60) as resp, open("haos_generic-x86-64-18.4.img.xz", "wb") as out_file:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            out_file.write(chunk)
            print(".", end="", flush=True)
    print("\nDownload complete: haos_generic-x86-64-18.4.img.xz")
except Exception as e:
    print(f"\nError downloading: {e}")
