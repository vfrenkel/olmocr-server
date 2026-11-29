#!/usr/bin/env bash
# Transcribe images with olmocr.pipeline against the vLLM started by vllm.sh (waits for it to be ready).
# Writes <out_dir>/<image name>.md for each image.
# Usage: ocr.sh <out_dir> <image>...
set -euo pipefail

out="$1"
shift

ws="$(mktemp -d)"
trap 'rm -rf "$ws"' EXIT

source "$HOME/olmocr-venv/bin/activate"

# olmocr only takes PNG/JPEG, and its img2pdf call makes a page per frame, so iPhone MPO JPEGs
# (photo + HDR gain map) get transcribed twice. Pass a single-frame JPEG copy of HEIC/multi-frame images.
mkdir "$ws/inputs"
mapfile -t images < <(python - "$ws/inputs" "$@" <<'EOF'
import sys
from pathlib import Path
from PIL import Image
from pillow_heif import register_heif_opener

register_heif_opener()
for path in sys.argv[2:]:
    with Image.open(path) as im:
        if im.format not in ("JPEG", "PNG") or getattr(im, "n_frames", 1) > 1:
            path = str(Path(sys.argv[1]) / (Path(path).stem + ".jpg"))
            im.convert("RGB").save(path, "JPEG", quality=95, exif=im.info.get("exif", b""), icc_profile=im.info.get("icc_profile"))
    print(path)
EOF
)

python -m olmocr.pipeline "$ws" --markdown \
    --server http://127.0.0.2:30025/v1 --model olmocr \
    --pdfs "${images[@]}"

mkdir -p "$out"
count=0
while IFS= read -r -d '' md; do
    cp "$md" "$out/"
    count=$((count + 1))
done < <(find "$ws/markdown" -name '*.md' -print0 2>/dev/null)

echo "wrote $count of $# files to $out"
[ "$count" -eq $# ]
