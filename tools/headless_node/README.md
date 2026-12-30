# Sepian headless node

This folder turns a Debian or Ubuntu computer into a headless Sepian peer
node. A headless node runs without a screen, desktop or usable GPU. It takes
CPU-only work off Adam and joins the same network switch with one Ethernet
cable.

What the setup installs:

| Part | What it does |
| --- | --- |
| `sepian-node-sul.service` | Runs `eva_sul_server.py`: the SUL peer server on port 9999. It also pushes the person detector's signal file to Adam as `person_signal` events. |
| `sepian-person-detector.service` | Installed but off by default. Runs `plugins/person_detector.py` on the CPU. Needs a USB camera. |
| Ollama (CPU) | `nomic-embed-text` (embeddings), `qwen3:4b-instruct` (supervisor) and `moondream:latest` (camera vision), reachable at port 11434. Skip with `--no-ollama`. |
| `sepian-node-wifi` | Joins Wi-Fi from a terminal or SSH, so no screen is needed. Saves the connection for every boot. |
| Avahi | Advertises the node as `sepian-node.local` on the LAN. |
| `multi-user.target` | Boots without a desktop login. Revert with `sudo systemctl set-default graphical.target`. |

Only small CPU packages are installed. There is no PyTorch and no CUDA on the
node. Ollama is limited to two loaded models at a time, one request at a
time, so the box fits in 8 GB RAM.

## Install on the new node

1. Connect the Ethernet cable to the same switch as Adam and put the USB
   stick in the new computer. It mounts as **SEPIAN-NODE**.
2. Open a terminal on the new computer (or SSH into it) and run:

       sudo bash /media/$USER/SEPIAN-NODE/install.sh

   The wired port gets an address by DHCP. Useful options:

       --name Eva                  SUL node name (default Eva)
       --hostname sepian-node      LAN name (becomes sepian-node.local)
       --port 9999                 SUL listening port
       --camera 0                  camera index for the person detector
       --with-detector             also enable and start the person detector
       --wifi-ssid NAME \\
       --wifi-password PASS        join Wi-Fi now and at every boot
       --no-ollama                 skip Ollama and the model downloads
       --uninstall                 remove the node services and files

   The Ollama models download about 5 GB. The installer prints the node's
   address and mDNS name when it finishes.

3. On Adam, run the helper from the Sepian workspace:

       python3 tools/headless_node/point_adam.py \
           --node-url http://sepian-node.local:11434 \
           --sul-host sepian-node.local --restart

   Use the LAN IP instead of `sepian-node.local` if mDNS does not resolve,
   for example `--node-url http://10.0.0.50:11434 --sul-host 10.0.0.50`.
   The helper:
   - sets `embeddings_url` and `supervisor_url` in
     `~/sepian_server_mount/config.json` to the node's Ollama;
   - sets `CameraVisionPlugin.moonbeam_url` in `plugins/plugin_config.json`
     to the node and puts `vision_num_gpu` at `0` (CPU only);
   - writes `~/.config/systemd/user/sepian-web.service.d/sepian-node.conf`
     with `EVA_HOST`, `EVA_SUL_PORT` and `SEPIAN_PEER_NAME`;
   - backs up both JSON files once as `*.before-node`.

## Person detector signal back to Adam

The person detector writes one JSON file on the node:

    /var/lib/sepian-node/sepian_person_signal

`sepian-node-sul.service` watches that file. When someone appears, moves or
leaves, it sends a `person_signal` event to every connected peer:

    {"present": true, "signal": { ...same payload as the local file... }}
    {"present": false, "signal": {}}

It also sends the current signal to a peer as soon as it connects. On Adam,
`sepian_app_core.py` receives `person_signal` over SUL and writes the same
payload (with `source_node` and `received_at`) to Adam's
`sepian_person_signal` file. Adam's ManagerPlugin, Boundary Layer gaze
tracking and hand pointer already watch that file, so the far camera works
through the same code paths as a local camera.

If the SUL link dies while someone is still in view, Adam's
`_signal_alive()` treats the forwarded signal as stale after 15 seconds and
removes it, so a ghost person does not stay on screen. A locally written
signal is not affected by that rule.

The same SUL server can answer Adam's approval checks (`request_ai_audit`)
and peer-relay questions with the node's local `qwen3:4b-instruct` model
(`OLLAMA_MODEL` / `SUL_LLM_URL` in `/etc/sepian-node.conf`).

There is no extra port or password for this: it travels over the SUL link
that Adam opens to the node on port 9999. No preview image is sent; only the
JSON presence/identity/gaze/hand signal.

## Person detector on the node

The detector uses the CPU only (`SEPIAN_FACE_DEVICE=cpu`) and skips the hand
mouse hand-off (`SEPIAN_PERSON_HANDOFF=0`), which is for a desktop node.

1. Plug a USB camera into the node.
2. Enroll a face while the detector is stopped:

       sudo systemctl stop sepian-person-detector
       sudo -u sepian-node python3 /opt/sepian-node/plugins/person_detector.py \
           --enroll David --face-dir /var/lib/sepian-node/face_profiles --camera 0

3. Start it and watch the log:

       sudo systemctl enable --now sepian-person-detector
       journalctl -u sepian-person-detector -f

Faces are stored on the node in `/var/lib/sepian-node/face_profiles`. The
detector writes its presence signal to
`/var/lib/sepian-node/sepian_person_signal` and a preview image to
`/var/lib/sepian-node/sepian_camera_preview.png`.

## Network setup without a screen

Wired Ethernet on the same switch as Adam takes an address by DHCP with no
setup. The node advertises itself as `sepian-node.local` (Avahi), so from
Adam:

    ssh <user>@sepian-node.local
    curl -s http://sepian-node.local:11434/api/tags

For Wi-Fi, with no monitor or keyboard attached, connect over Ethernet/SSH or
use a local terminal and run:

    sudo sepian-node-wifi --scan
    sudo sepian-node-wifi "Wi-Fi name" "password"
    sudo sepian-node-wifi --status

The helper uses NetworkManager (`nmcli`) and saves the connection as
`sepian-node-wifi` with autoconnect on, so the box rejoins that Wi-Fi at
every boot. Omit the password for an open network. The installer can do the
same during setup with `--wifi-ssid` and `--wifi-password`.

## Other CPU work

Add another systemd service on the node for any other background job. Keep it
under `MemoryMax=` and without a GPU. Examples: image resizing, OCR, file
indexing, or a second camera detector.

Settings live in `/etc/sepian-node.conf`:

    SEPIAN_NODE_NAME=Eva
    SUL_PORT=9999
    SUL_BIND=0.0.0.0
    SEPIAN_CAM_INDEX=0
    SEPIAN_FACE_DEVICE=cpu
    SEPIAN_PERSON_HANDOFF=0
    OLLAMA_MODEL=qwen3:4b-instruct
    SUL_LLM_URL=http://127.0.0.1:11434/api/generate

After editing, restart the services:

    sudo systemctl restart sepian-node-sul sepian-person-detector

## Where the files go

| Path | Purpose |
| --- | --- |
| `/opt/sepian-node/` | SUL server and person detector files |
| `/etc/sepian-node.conf` | Node settings |
| `/var/lib/sepian-node/` | Data: face profiles, signal, preview, hand session file |
| `/usr/local/sbin/sepian-node-wifi` | Wi-Fi helper for a screenless node |
| `/etc/systemd/system/sepian-node-sul.service` | SUL peer server and signal forwarder |
| `/etc/systemd/system/sepian-person-detector.service` | Person detector unit |
| `/etc/systemd/system/ollama.service.d/sepian-node.conf` | Ollama LAN/CPU limits |

## Rebuild the USB folder from the workspace

    bash tools/headless_node/pack.sh /tmp/SEPIAN-NODE

Then copy that folder onto the SEPIAN-NODE partition of the USB stick.
