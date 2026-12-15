#!/usr/bin/env bash
# Start the read-only dashboard on the server, under a memory limit (CLAUDE.md rule 5).
# Run from the repository root. Binds to 127.0.0.1 only; reach it through an SSH tunnel.
#   dashboard/run.sh [port]      (default 8765)
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="${1:-8765}"
free -m
exec systemd-run --user --scope -p MemoryMax=64M -p MemoryHigh=48M -p CPUQuota=25% -p TasksMax=32 \
  .venv/bin/python dashboard/dash_server.py --port "$PORT"
