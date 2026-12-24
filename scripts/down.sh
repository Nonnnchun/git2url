#!/usr/bin/env bash
# Delete the cluster, the registry, every image built for it and git2url's own data.
set -euo pipefail
cd "$(dirname "$0")/.."
kind delete cluster --name git2url
docker rm --force --volumes git2url-registry
mapfile -t images < <(docker images --quiet --filter 'reference=localhost:5001/*' | sort -u)
((${#images[@]} == 0)) || docker rmi --force "${images[@]}" >/dev/null
rm -rf data
