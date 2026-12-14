#!/usr/bin/env bash
# One-time setup for personal-agent-bench inside WSL Ubuntu (run as root).
#   wsl -d Ubuntu -u root -- env LUCID_SRC="$(wslpath '<lucid folder>')" bash <lucid>/bench/wsl_setup.sh
# Installs Docker Engine (not Docker Desktop), git, make, uv and harbor==0.27.0,
# clones the benchmark to /root/personal-agent-bench, copies Lucid (without .env,
# data/ and storage/) to /root/lucid, and builds the benchmark image.
set -euo pipefail
: "${LUCID_SRC:?set LUCID_SRC to the lucid folder (a /mnt/c/... path)}"
export DEBIAN_FRONTEND=noninteractive

apt-get update -q
apt-get install -y -q docker.io git make curl ca-certificates rsync
apt-get install -y -q docker-compose-v2 || apt-get install -y -q docker-compose-plugin || true
apt-get install -y -q docker-buildx || true

# Docker Hub limits downloads without a login (429 Too Many Requests); use Google's mirror of it.
mkdir -p /etc/docker
[ -f /etc/docker/daemon.json ] || echo '{"registry-mirrors": ["https://mirror.gcr.io"]}' > /etc/docker/daemon.json
if command -v systemctl >/dev/null && systemctl is-system-running >/dev/null 2>&1; then
  systemctl enable docker && systemctl restart docker
else
  service docker restart || (nohup dockerd >/var/log/dockerd.log 2>&1 &)
fi
for _ in $(seq 1 30); do docker info >/dev/null 2>&1 && break; sleep 1; done
docker info >/dev/null
docker compose version

if ! command -v uv >/dev/null && [ ! -x /root/.local/bin/uv ]; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
export PATH=/root/.local/bin:$PATH
uv tool install --python 3.12 harbor==0.27.0 || uv tool upgrade harbor
harbor --version || true

[ -d /root/personal-agent-bench/.git ] || git clone https://github.com/traceroot-ai/personal-agent-bench /root/personal-agent-bench
rsync -a --delete --exclude .env --exclude data --exclude storage \
  --exclude __pycache__ --exclude .pytest_cache "$LUCID_SRC"/ /root/lucid/

docker pull -q mirror.gcr.io/library/python:3.12-slim
docker tag mirror.gcr.io/library/python:3.12-slim python:3.12-slim
cd /root/personal-agent-bench
make image
echo "SETUP DONE"
