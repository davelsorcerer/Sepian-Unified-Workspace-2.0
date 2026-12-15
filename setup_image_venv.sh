#!/usr/bin/env bash
# Install the image service's Python dependencies into Adam's apps venv.
#
#     ./setup_image_venv.sh                 # uses ~/apps/venv
#     ./setup_image_venv.sh /path/to/venv   # any other virtualenv
#
# torch is the big one: the CPU-only wheel is a few hundred MB, the CUDA build
# (chosen automatically when nvidia-smi exists) is several GB.
set -eu

VENV="${1:-$HOME/apps/venv}"
PY="$VENV/bin/python"
if [ ! -x "$PY" ]; then
  echo "No python at $PY" >&2
  echo "Pass the venv path: ./setup_image_venv.sh /path/to/venv" >&2
  exit 1
fi

echo "Using $PY"
"$PY" -m pip install --upgrade pip

if command -v nvidia-smi >/dev/null 2>&1; then
  # Plain `pip install torch` now resolves to a CUDA 13 build, which needs a
  # 580+ driver; this box runs 550, so pin the CUDA 12.4 wheels instead.
  echo "GPU detected: installing the CUDA 12.4 build of torch (driver 550 compatible)"
  "$PY" -m pip install torch --index-url https://download.pytorch.org/whl/cu124
else
  echo "No GPU detected: installing the CPU-only torch build (much smaller)"
  "$PY" -m pip install torch --index-url https://download.pytorch.org/whl/cpu
fi

"$PY" -m pip install diffusers accelerate transformers safetensors Pillow

"$PY" - <<'EOF'
import torch, diffusers, accelerate, transformers, PIL
print("torch", torch.__version__, "cuda", torch.cuda.is_available())
print("diffusers", diffusers.__version__, "accelerate", accelerate.__version__)
print("transformers", transformers.__version__, "Pillow", PIL.__version__)
EOF
