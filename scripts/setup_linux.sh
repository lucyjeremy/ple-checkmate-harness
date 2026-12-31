#!/usr/bin/env bash
# Prepares a fresh Ubuntu 24.04 machine (a rented VM or WSL) for dev runs:
# Docker, uv, Harbor, the PLE kit, this repository, and a private key file.
#
#   git clone https://github.com/lucyjeremy/ple-checkmate-harness.git
#   bash ple-checkmate-harness/scripts/setup_linux.sh
#
# Safe to run again: it skips what is already there, and asks for the keys again
# only if they did not work.
set -euo pipefail
cd ~
echo "[1/4] system packages (a few minutes)"
# A new machine may still be running its own first updates.
for _ in $(seq 30); do sudo apt-get update -qq 2>/dev/null && break || sleep 10; done
packages="git curl tmux docker.io docker-buildx docker-compose-v2"
sudo env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a \
  apt-get -o DPkg::Lock::Timeout=300 install -y -qq $packages >/dev/null
sudo usermod -aG docker "$USER"

echo "[2/4] uv and Harbor"
export PATH="$HOME/.local/bin:$PATH"
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null 2>&1
uv tool install --quiet harbor==0.20.0 --with websockets

echo "[3/4] the PLE kit and this repository"
[ -d ple-kit ] || git clone -q https://github.com/google-research/ple.git ple-kit
[ -d ple-checkmate-harness ] || git clone -q https://github.com/lucyjeremy/ple-checkmate-harness.git

echo "[4/4] keys"
keys=ple-kit/local.env # ignored by git
works() { # name, URL, header: a free request that only a working key passes
  if printf '%s\n' "$3" | curl -fsSL -o /dev/null -H @- -H 'anthropic-version: 2023-06-01' "$2" 2>/dev/null; then
    echo "  OK    $1"
  else
    echo "  FAIL  $1"
    return 1
  fi
}
if [ ! -f "$keys" ]; then
  echo "Paste each one and press Enter. Nothing appears while you paste."
  echo "(붙여 넣고 Enter를 누르세요. 화면에는 아무것도 안 보이는 게 정상입니다.)"
  read -rsp "Hugging Face token (hf_...): " hf </dev/tty && echo
  read -rsp "Claude API key (sk-ant-...): " api </dev/tty && echo
  hf=${hf//[[:space:]]/} api=${api//[[:space:]]/}
  data=https://huggingface.co/datasets/google/physical-engineerings-last-exam/resolve/main/release.json
  good=yes
  works "Hugging Face token and dataset access" "$data" "Authorization: Bearer $hf" || good=no
  works "Claude API key" https://api.anthropic.com/v1/models "x-api-key: $api" || good=no
  if [ "$good" = no ]; then
    echo "Nothing was saved. Run this script again to re-enter the keys. (키가 안 맞아요. 다시 실행해 주세요.)"
    exit 1
  fi
  (umask 077 && printf 'HF_TOKEN=%s\nANTHROPIC_API_KEY=%s\n' "$hf" "$api" >"$keys")
fi
echo
echo "READY (설치 끝). Close this window and open it again, then run:"
echo "  cd ~/ple-checkmate-harness && scripts/dev.sh try1 anthropic/claude-haiku-5-5 wind-diaphragm-shear CACHE_TTL=5m TASK_USD_CAP=5"
