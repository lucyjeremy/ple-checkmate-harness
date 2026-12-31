#!/usr/bin/env bash
# Prepares a fresh Ubuntu 24.04 machine (a rented VM or WSL) for dev runs:
# Docker, uv, Harbor, the PLE kit, this repository, and a private key file.
#
#   curl -fsSL https://raw.githubusercontent.com/lucyjeremy/ple-checkmate-harness/main/scripts/setup_linux.sh -o setup.sh
#   bash setup.sh
set -euo pipefail
cd ~
sudo apt-get update -qq
sudo apt-get install -y -qq git curl tmux docker.io docker-buildx docker-compose-v2
sudo usermod -aG docker "$USER"
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv tool install --quiet harbor==0.20.0 --with websockets
[ -d ple-kit ] || git clone -q https://github.com/google-research/ple.git ple-kit
[ -d ple-checkmate-harness ] || git clone -q https://github.com/lucyjeremy/ple-checkmate-harness.git

keys=ple-kit/local.env # ignored by git
if [ ! -f "$keys" ]; then
  echo "Paste each key and press Enter. Nothing is shown while you paste."
  read -rsp "Hugging Face read token: " hf </dev/tty && echo
  read -rsp "Anthropic API key: " api </dev/tty && echo
  (umask 077 && printf 'HF_TOKEN=%s\nANTHROPIC_API_KEY=%s\n' "$hf" "$api" >"$keys")
fi
echo
echo "Ready. Log out and in again (Docker needs it), then run:"
echo "  cd ~/ple-checkmate-harness && scripts/dev.sh try1 anthropic/claude-haiku-5-5 wind-diaphragm-shear CACHE_TTL=5m TASK_USD_CAP=5"
