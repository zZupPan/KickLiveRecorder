#!/usr/bin/env bash
# Build and push the recording-stack image to a registry:
#   kickliverecorder — streamerREC video recorder + integrated Kick chat
#                      recorder (7TV emotes), one container, one port (8080).
# Run this whenever you want a new version, then redeploy.
#
# Usage:  ./scripts/build-and-push.sh [tag]     (default tag: latest)
#         REG=registry.example.com/you ./scripts/build-and-push.sh   (your own registry)
set -euo pipefail

TAG="${1:-latest}"
REG="${REG:-gitea.hrasci.eu/zzuppan}"

cd "$(dirname "$0")/.."

echo "==> Logging in check (run 'docker login ${REG%%/*}' first if this fails)"

echo "==> Building $REG/kickliverecorder:$TAG"
docker build --pull -t "$REG/kickliverecorder:$TAG" .
docker push "$REG/kickliverecorder:$TAG"

echo
echo "Pushed: $REG/kickliverecorder:$TAG"
echo "Redeploy to run it: docker compose pull && docker compose up -d"
