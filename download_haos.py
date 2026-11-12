import urllib.request
import json

url = "https://api.github.com/repos/home-assistant/operating-system/releases/latest"
req = urllib.request.Request(url, headers={"User-Agent": "Sepian"})
try:
    with urllib.request.urlopen(req) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    assets = data.get("assets", [])
    download_url = None
    for asset in assets:
        name = asset.get("name", "")
        if "generic-x86-64" in name and name.endswith(".img.xz"):
            download_url = asset.get("browser_download_url")
            print(f"Found asset: {name} -> {download_url}")
            break
    if download_url:
        print("Downloading...")
        urllib.request.urlretrieve(download_url, "haos_generic-x86-64.img.xz")
        print("Download complete: haos_generic-x86-64.img.xz")
    else:
        print("Could not find generic-x86-64 img.xz in latest release assets.")
except Exception as e:
    print(f"Error: {e}")
