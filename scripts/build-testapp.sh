#!/usr/bin/env bash
# Build both test app images (testapp:v1, testapp:v2) from the same Dockerfile.
set -euo pipefail
cd "$(dirname "$0")/../testapp"
for v in v1 v2; do
  docker build -q -t "testapp:$v" --build-arg "VERSION=$v" .
done
docker image ls testapp --format '{{.Repository}}:{{.Tag}} {{.Size}}'
