#!/usr/bin/env bash
# Prepares a fresh Ubuntu 24.04 machine (a rented VM or WSL) for dev runs:
# Docker, uv, Harbor, the PLE kit, this repository, and a private key file.
#
#   git clone https://github.com/lucyjeremy/ple-checkmate-harness.git
#   bash ple-checkmate-harness/scripts/setup_linux.sh
#
# Safe to run again: it skips what is already there, keys that work included.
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
touch "$keys" && chmod 600 "$keys"
have() { grep -qs "^$1=." "$keys"; }
save() { printf '%s=%s\n' "$1" "$2" >>"$keys" && echo "  OK    $1"; }
status() { # URL, header: the HTTP status of a free request
  printf '%s\n' "$2" | curl -sL --retry 3 --retry-all-errors -o /dev/null -w '%{http_code}' \
    -H @- -H 'anthropic-version: 2023-06-01' "$1" 2>/dev/null || true
}
ask() { # prompt: sets $key, without spaces
  read -rsp "$1: " key </dev/tty || { echo "No input: stopped."; exit 1; }
  echo
  key=${key//[[:space:]]/}
}
page=https://huggingface.co/datasets/google/physical-engineerings-last-exam
have HF_TOKEN && have ANTHROPIC_API_KEY || {
  echo "Paste a key and press Enter. Nothing appears while you paste; Ctrl+C stops."
  echo "(붙여 넣고 Enter. 화면에는 아무것도 안 보이는 게 정상이에요.)"
}
until have HF_TOKEN; do
  ask "Hugging Face token (hf_...)"
  code=$(status https://huggingface.co/api/whoami-v2 "Authorization: Bearer $key")
  if [ "$code" != 200 ]; then
    echo "  FAIL  Hugging Face does not accept this token (status $code)."
    echo "        토큰이 틀렸거나 삭제된 거예요. Read 종류로 새로 만들어 붙여 넣으세요: https://huggingface.co/settings/tokens"
    continue
  fi
  code=$(status "$page/resolve/main/release.json" "Authorization: Bearer $key")
  if [ "$code" != 200 ]; then
    echo "  FAIL  The token works, but it cannot read the dataset (status $code)."
    echo "        토큰은 맞는데 연습문제를 볼 권한이 없어요. 같은 계정으로 신청했는지, 토큰 종류가 Read인지 확인하세요: $page"
    continue
  fi
  save HF_TOKEN "$key"
done
until have ANTHROPIC_API_KEY; do
  ask "Claude API key (sk-ant-...)"
  code=$(status https://api.anthropic.com/v1/models "x-api-key: $key")
  if [ "$code" != 200 ]; then
    echo "  FAIL  The Claude API does not accept this key (status $code)."
    echo "        키가 틀렸거나 삭제된 거예요. 새로 만들어 붙여 넣으세요: https://platform.claude.com/keys/api-keys"
    continue
  fi
  save ANTHROPIC_API_KEY "$key"
done
echo
echo "READY (설치 끝). Close this window and open it again, then run:"
echo "  cd ~/ple-checkmate-harness && scripts/dev.sh try1 anthropic/claude-haiku-5-5 wind-diaphragm-shear CACHE_TTL=5m TASK_USD_CAP=5"
