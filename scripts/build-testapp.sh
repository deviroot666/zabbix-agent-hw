#!/usr/bin/env bash
# Build the test app images from the same Dockerfile:
#   testapp:v1, testapp:v2   from app.py (v2's fault is chosen at deploy time)
#   testapp:v3, testapp:v4   from src_v3/app.py, src_v4/app.py (faults written in the source; fix scenarios)
#   testapp-test:latest      sandbox image with pytest for the fix stage (needs network for this build only)
# Each image is labelled with the commit it was built from (testapp.commit); the orchestrator
# refuses to start a scenario when the image sources changed since that commit.
set -euo pipefail
cd "$(dirname "$0")/../testapp"
SOURCES="app.py Dockerfile src_v3/app.py src_v4/app.py Dockerfile.test"
if [ -n "$(git status --porcelain -- $SOURCES)" ]; then
  echo "testapp sources ($SOURCES) have uncommitted changes; commit (and pull) first" >&2
  exit 1
fi
COMMIT=$(git rev-parse HEAD)
for v in v1 v2; do
  docker build -q -t "testapp:$v" --build-arg "VERSION=$v" --label "testapp.commit=$COMMIT" .
done
for v in v3 v4; do
  docker build -q -t "testapp:$v" --build-arg "VERSION=$v" --build-arg "SRC=src_$v/app.py" \
    --label "testapp.commit=$COMMIT" .
done
docker build -q -t testapp-test:latest -f Dockerfile.test --label "testapp.commit=$COMMIT" .
docker image ls --format '{{.Repository}}:{{.Tag}} {{.Size}}' | grep -E '^testapp(-test)?:' | grep -v -- '-fix-'
echo "labelled with commit ${COMMIT:0:12}"
