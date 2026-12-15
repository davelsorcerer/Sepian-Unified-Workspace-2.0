#!/usr/bin/env bash
# ----------------------------------------------------------------------
# Turn a second Linux box into the embedding server for Sepian.
#
# Run this ON THE OTHER MACHINE (the one with free CPU / a working GPU).
# Sepian on this machine sends:
#   * every notebook section during --reindex   (indexing budget: 30s)
#   * the query for every LLM turn              (recall budget: 6s)
# to http://<that-machine>:11434/v1/embeddings
#
# Model MUST be nomic-embed-text (768-d) -- the on-disk index in
# docs/notebook_embeddings.npz is 768-d, and a different model would
# invalidate every stored vector and force a permanent reindex.
#
# After running it, print the machine's address:
#     hostname -I
# and hand that IP back to Sepian (I set embeddings_url to it).
# ----------------------------------------------------------------------
set -euo pipefail

MODEL="nomic-embed-text"
PORT=11434

echo "== 1/5 Ollama =="
if ! command -v ollama >/dev/null 2>&1; then
    echo "   installing..."
    curl -fsSL https://ollama.com/install.sh | sh
else
    echo "   already installed: $(ollama --version 2>/dev/null || true)"
fi

echo "== 2/5 Make it listen on the LAN (default is 127.0.0.1 only) =="
# Without this, Sepian's machine gets "connection refused" instantly and
# recall silently degrades to tag search.
sudo mkdir -p /etc/systemd/system/ollama.service.d
sudo tee /etc/systemd/system/ollama.service.d/sepian.conf >/dev/null <<'EOF'
[Service]
Environment="OLLAMA_HOST=0.0.0.0:11434"
# Keep the model resident. Default keep_alive is 5m, after which the
# runner unloads and every query-embedding call pays a fresh model load
# (~1-3s) -- on the per-turn recall path that is the difference between
# ~150ms and a visible pause on every message.
Environment="OLLAMA_KEEP_ALIVE=24h"
EOF
sudo systemctl daemon-reload
sudo systemctl restart ollama
sleep 3

echo "== 3/5 Pull the model =="
ollama pull "$MODEL"

echo "== 4/5 Firewall =="
if command -v ufw >/dev/null 2>&1 && sudo ufw status 2>/dev/null | grep -q "Status: active"; then
    sudo ufw allow from any to any port "$PORT" proto tcp
    echo "   ufw rule added for port $PORT"
else
    echo "   ufw not active -- check firewalld/iptables if the test below fails"
fi

echo "== 5/5 Verify (must return 768 numbers) =="
sleep 2
curl -s -m 30 "http://127.0.0.1:$PORT/v1/embeddings" \
    -H 'Content-Type: application/json' \
    -d "{\"model\":\"$MODEL\",\"input\":\"hello from the embedding server\"}" \
    | head -c 120
echo
echo
echo "Reachable-from-LAN test (run FROM THE SEPIAN MACHINE):"
echo "  curl -s -m 10 http://<THIS-IP>:$PORT/v1/embeddings -H 'Content-Type: application/json' \\"
echo "    -d '{\"model\":\"$MODEL\",\"input\":\"hello\"}' | head -c 120"
echo
echo "This machine's address: $(hostname -I 2>/dev/null | awk '{print $1}')"
