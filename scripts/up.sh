#!/usr/bin/env bash
# Create the cluster and the image registry. Safe to run again.
set -euo pipefail
cd "$(dirname "$0")/.."

for tool in docker kind kubectl git python3; do
  command -v "$tool" >/dev/null || { echo "Please install $tool first"; exit 1; }
done

python3 -c 'import sys, ensurepip; sys.exit(sys.version_info < (3, 10))' 2>/dev/null ||
  { echo "Please install Python 3.10 or newer with venv (Ubuntu: sudo apt install python3-venv)"; exit 1; }

grep -qx git2url <<<"$(kind get clusters 2>/dev/null)" ||
  kind create cluster --config deploy/kind.yaml

docker inspect git2url-registry >/dev/null 2>&1 ||
  docker run -d --restart=unless-stopped --name git2url-registry \
    -p 127.0.0.1:5001:5000 --network kind registry:2 >/dev/null
docker start git2url-registry >/dev/null

# Inside the cluster "localhost:5001" would mean the node itself. This file
# points it at the registry container, so one image name works everywhere.
for node in $(kind get nodes --name git2url); do
  docker exec -i "$node" sh -c 'mkdir -p /etc/containerd/certs.d/localhost:5001 &&
    cat >/etc/containerd/certs.d/localhost:5001/hosts.toml' <<<'[host."http://git2url-registry:5000"]'
done

kubectl --context kind-git2url apply --server-side -f deploy/traefik.yaml >/dev/null
kubectl --context kind-git2url -n traefik rollout status deployment/traefik --timeout=180s
echo "Ready. Next: scripts/run.sh"
