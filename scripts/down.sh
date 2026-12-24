#!/usr/bin/env bash
# Delete the cluster, the registry and git2url's own data.
set -euo pipefail
cd "$(dirname "$0")/.."
kind delete cluster --name git2url
docker rm -f git2url-registry
rm -rf data
