import urllib.request
import json

url = "https://api.github.com/repos/home-assistant/operating-system/releases"
req = urllib.request.Request(url, headers={"User-Agent": "Sepian"})
try:
    with urllib.request.urlopen(req) as resp:
        releases = json.loads(resp.read().decode("utf-8"))
    for rel in releases[:3]:
        print(f"Tag: {rel.get('tag_name')}")
        for asset in rel.get("assets", []):
            print(f"  - {asset.get('name')}")
except Exception as e:
    print(f"Error: {e}")
