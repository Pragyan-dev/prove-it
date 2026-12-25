#!/bin/bash
# Prepare a dedicated Ubuntu 24.04 x64 machine. Run once from the project folder.
set -euo pipefail
. /etc/os-release
[[ $VERSION_ID == 24.04 && $(uname -m) == x86_64 ]] || { echo "Needs Ubuntu 24.04 x64" >&2; exit 2; }
sudo hostnamectl set-hostname prove-azure
grep -q prove-azure /etc/hosts || echo "127.0.1.1 prove-azure" | sudo tee -a /etc/hosts >/dev/null
if ! command -v make >/dev/null; then
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq make=4.3-4.1build2 >/dev/null
fi
sudo mkdir -p /opt/prove && sudo chown "$(id -u):$(id -g)" /opt/prove
umask 077
mkdir -p .lab/bin results artifacts
install -m 700 lab/azure_limactl.sh .lab/bin/limactl
if [[ ! -x .lab/bin/uv ]]; then
  curl -fsSL --retry 3 https://github.com/astral-sh/uv/releases/download/0.9.18/uv-x86_64-unknown-linux-gnu.tar.gz -o .lab/uv.tgz
  echo "c2def3db178ade63933fa15ffc96e882c196ce53e06173dcee05b36c5f6f68f5  .lab/uv.tgz" | sha256sum -c -
  tar xzf .lab/uv.tgz -C .lab/bin --strip-components=1 uv-x86_64-unknown-linux-gnu/uv
fi
[[ -x .venv/bin/python ]] || .lab/bin/uv venv --python /usr/bin/python3.12 .venv
.lab/bin/uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python -m pytest -q -p no:cacheprovider 2>&1 | tail -1
echo "Azure machine ready"
