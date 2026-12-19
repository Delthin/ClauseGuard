#!/bin/sh
set -eu
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"
printf "ClauseGuard 启动后，请打开 http://127.0.0.1:8741/\n"
exec uv run --locked clauseguard serve --port 8741
