#!/usr/bin/env bash
# vllm.sh: serve olmOCR on 127.0.0.2:30025 in the foreground. vllm.sh stop: stop it.
set -euo pipefail

pidfile=/tmp/olmocr-vllm.pid

if [ "${1:-}" = stop ]; then
    if [ -f "$pidfile" ]; then
        kill "$(cat "$pidfile")" 2>/dev/null || true
        rm -f "$pidfile"
    fi
    exit 0
fi

source "$HOME/olmocr-venv/bin/activate"
echo $$ > "$pidfile"
# Settings match olmocr.pipeline's internal server. WSL mirrored networking routes
# 127.0.0.1 TCP through Windows, which drops connections; 127.0.0.2 stays local.
exec vllm serve "$HOME/models/olmOCR-2-7B-1025-FP8" \
    --host 127.0.0.2 --port 30025 \
    --served-model-name olmocr \
    --max-model-len 16384 \
    --limit-mm-per-prompt '{"video": 0}' \
    --disable-log-requests \
    > /tmp/olmocr-vllm.log 2>&1
