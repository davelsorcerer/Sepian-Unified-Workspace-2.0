#!/usr/bin/env python3
"""Point Adam at the headless node.

Run this on Adam after the node is on the network. It moves the CPU-only
Ollama work (embeddings, supervisor, camera vision) to the node and tells
Adam's SUL link where to find the node, so the node's person detector signal
comes back over SUL.

    python3 tools/headless_node/point_adam.py --node-url http://sepian-node.local:11434
    python3 tools/headless_node/point_adam.py --node-url http://10.0.0.50:11434
        --restart

The node address can be its mDNS name (sepian-node.local) or its LAN IP.
Files are backed up once as *.before-node.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[2]


def _read_json(path):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, (dict, list)):
        raise SystemExit(f"{path}: not a JSON object")
    return data


def _write_json(path, data, backup_suffix=".before-node"):
    path = Path(path)
    backup = path.with_name(path.name + backup_suffix)
    if not backup.exists():
        shutil.copy2(path, backup)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def point_config(config_path, plugin_path, node_url):
    """Move the CPU Ollama settings to node_url. Returns a list of changes."""
    changes = []
    cfg = _read_json(config_path)
    if cfg.get("embeddings_url") != node_url:
        changes.append(("embeddings_url", cfg.get("embeddings_url"), node_url))
    cfg["embeddings_url"] = node_url
    if not str(cfg.get("embeddings_model") or "").strip():
        cfg["embeddings_model"] = "nomic-embed-text"
    if cfg.get("supervisor_url") != node_url:
        changes.append(("supervisor_url", cfg.get("supervisor_url"), node_url))
    cfg["supervisor_url"] = node_url
    if not str(cfg.get("supervisor_model") or "").strip():
        cfg["supervisor_model"] = "qwen3:4b-instruct"
    _write_json(config_path, cfg)

    plugins = _read_json(plugin_path)
    cam = plugins.get("CameraVisionPlugin")
    if isinstance(cam, dict):
        options = cam.setdefault("config", {})
        if isinstance(options, dict):
            old = options.get("moonbeam_url")
            if old != node_url:
                changes.append(("CameraVisionPlugin.moonbeam_url", old, node_url))
            options["moonbeam_url"] = node_url
            # The node has no usable GPU; Ollama must keep the vision model
            # on its CPU.
            if options.get("vision_num_gpu") != 0:
                changes.append(("CameraVisionPlugin.vision_num_gpu",
                                options.get("vision_num_gpu"), 0))
            options["vision_num_gpu"] = 0
            _write_json(plugin_path, plugins)
    return changes


def write_sul_dropin(service, host, port, peer_name):
    """Set EVA_HOST/EVA_SUL_PORT/SEPIAN_PEER_NAME for the web user unit."""
    unit_dir = Path.home() / ".config/systemd/user"
    unit = unit_dir / service
    if not unit.exists():
        return None
    dropin = unit_dir / f"{service}.d" / "sepian-node.conf"
    dropin.parent.mkdir(parents=True, exist_ok=True)
    dropin.write_text(
        "# Written by tools/headless_node/point_adam.py\n"
        "[Service]\n"
        f"Environment=EVA_HOST={host}\n"
        f"Environment=EVA_SUL_PORT={port}\n"
        f"Environment=SEPIAN_PEER_NAME={peer_name}\n",
        encoding="utf-8",
    )
    return dropin


def main(argv=None):
    p = argparse.ArgumentParser(description="Point Adam at the headless node")
    p.add_argument("--node-url", default="http://sepian-node.local:11434",
                   help="node Ollama URL (default: %(default)s)")
    p.add_argument("--sul-host", default="",
                   help="node SUL host for the peer link (default: host of "
                        "--node-url without the http:// prefix)")
    p.add_argument("--peer-name", default="Eva",
                   help="name Adam calls the peer node (default: %(default)s)")
    p.add_argument("--config", default=str(Path.home() / "sepian_server_mount" /
                                            "config.json"))
    p.add_argument("--plugin-config", default=str(REPO / "plugins" /
                                                   "plugin_config.json"))
    p.add_argument("--service", default="sepian-web.service")
    p.add_argument("--no-sul", action="store_true",
                   help="do not write the SUL drop-in for the web service")
    p.add_argument("--restart", action="store_true",
                   help="restart the web user service after the changes")
    args = p.parse_args(argv)

    node_url = args.node_url.rstrip("/")
    if not node_url.startswith(("http://", "https://")):
        node_url = "http://" + node_url
    host = args.sul_host.strip() or urlparse(node_url).hostname or ""
    if not host:
        raise SystemExit("could not work out the node host; pass --sul-host")

    config_path = Path(args.config).expanduser()
    plugin_path = Path(args.plugin_config).expanduser()
    for path in (config_path, plugin_path):
        if not path.is_file():
            raise SystemExit(f"missing {path}")

    changes = point_config(config_path, plugin_path, node_url)
    if changes:
        for key, old, new in changes:
            print(f"{key}: {old!r} -> {new!r}")
    else:
        print("Ollama settings already point at the node.")

    dropin = None
    if not args.no_sul:
        dropin = write_sul_dropin(args.service, host, "9999", args.peer_name)
        if dropin is None:
            print(f"No user unit {args.service} found; set these for Adam: "
                  f"EVA_HOST={host} EVA_SUL_PORT=9999 "
                  f"SEPIAN_PEER_NAME={args.peer_name}")
        else:
            print(f"SUL peer link: {host}:9999 as '{args.peer_name}' "
                  f"({dropin})")

    if args.restart:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        rc = subprocess.run(["systemctl", "--user", "restart", args.service],
                            check=False).returncode
        if rc:
            print(f"Could not restart {args.service}; restart it yourself.",
                  file=sys.stderr)
            return rc
        print(f"Restarted {args.service}.")

    print("\nNode checks:")
    print(f"  Ollama: {node_url}  (nomic-embed-text, qwen3:4b-instruct, "
          f"moondream:latest)")
    print(f"  SUL:    {host}:9999")
    print("  If you did not pass --restart: systemctl --user restart "
          f"{args.service}")
    print("  Then: journalctl --user -u sepian-web -n 40 | grep SUL")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
