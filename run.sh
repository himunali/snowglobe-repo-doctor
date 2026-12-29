#!/bin/sh
# Start Snowglobe Repo Doctor inside a Fly.io Sprite.
# Service "http" (port 8080) is registered externally via sprite-env/flyctl;
# do NOT re-register here (it replaces the process definition).
set -e
cd "$(dirname "$0")"
PORT="${PORT:-8080}" exec python3 app.py
