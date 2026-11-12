import urllib.request

url = "https://github.com/home-assistant/operating-system/releases/download/18.4/haos_generic-x86-64-18.4.img.xz"
print(f"Downloading {url}...")
req = urllib.request.Request(url, headers={"User-Agent": "Sepian"})
try:
    with urllib.request.urlopen(req) as resp, open("haos_generic-x86-64-18.4.img.xz", "wb") as out_file:
        out_file.write(resp.read())
    print("Download complete: haos_generic-x86-64-18.4.img.xz")
except Exception as e:
    print(f"Error downloading: {e}")
