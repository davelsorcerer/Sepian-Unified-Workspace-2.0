import urllib.request
import json

url = "https://api.github.com/repos/home-assistant/operating-system/releases/latest"
req = urllib.request.Request(url, headers={"User-Agent": "Sepian"})
try:
    with urllib.request.urlopen(req) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    assets = data.get("assets", [])
    print(f"Release tag: {data.get('tag_name')}")
    for asset in assets:
        print(asset.get("name"))
except Exception as e:
    print(f"Error: {e}")
