#!/usr/bin/env bash
# OCR every image in a folder; text goes to a sibling "<folder>_text".
# Uses the running server's vLLM if there is one, otherwise starts one for this run.
# Usage: ocr-folder.sh <folder>   (Windows or WSL path)
set -euo pipefail

[ $# -eq 1 ] || { echo "usage: ocr-folder.sh <image folder>"; exit 1; }
here="$(dirname "$(realpath "$0")")"

in="$1"
case "$in" in
    [A-Za-z]:*|*\\*) in="$(wslpath -u "$in")" ;;
esac
in="$(realpath "$in")"

shopt -s nullglob nocaseglob
files=("$in"/*.png "$in"/*.jpg "$in"/*.jpeg "$in"/*.heic "$in"/*.heif)
shopt -u nocaseglob
[ ${#files[@]} -gt 0 ] || { echo "no .png/.jpg/.jpeg/.heic images in $in"; exit 1; }

ready() { curl -sf -m 2 -o /dev/null http://127.0.0.2:30025/v1/models; }

if ! ready; then
    echo "starting vLLM, takes 1-2 minutes (log: /tmp/olmocr-vllm.log)"
    bash "$here/vllm.sh" &
    vllm_pid=$!
    trap 'bash "$here/vllm.sh" stop' EXIT
    until ready; do
        kill -0 "$vllm_pid" 2>/dev/null || { echo "vLLM exited during startup:"; tail -n 20 /tmp/olmocr-vllm.log; exit 1; }
        sleep 2
    done
    echo "vLLM ready"
fi

bash "$here/ocr.sh" "${in%/}_text" "${files[@]}"
