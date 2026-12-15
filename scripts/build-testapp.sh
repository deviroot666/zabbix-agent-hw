#!/usr/bin/env bash
# Build both test app images (testapp:v1, testapp:v2) from the same Dockerfile.
# Each image is labelled with the commit it was built from (testapp.commit); the orchestrator
# refuses to start a scenario when the image sources changed since that commit.
set -euo pipefail
cd "$(dirname "$0")/../testapp"
if [ -n "$(git status --porcelain -- app.py Dockerfile)" ]; then
  echo "testapp/app.py or Dockerfile has uncommitted changes; commit (and pull) first" >&2
  exit 1
fi
COMMIT=$(git rev-parse HEAD)
for v in v1 v2; do
  docker build -q -t "testapp:$v" --build-arg "VERSION=$v" --label "testapp.commit=$COMMIT" .
done
docker image ls testapp --format '{{.Repository}}:{{.Tag}} {{.Size}}'
echo "labelled with commit ${COMMIT:0:12}"
