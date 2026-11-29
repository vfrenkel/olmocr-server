# olmocr-server

This is my complete personal setup to photograph handwritten notes on an iPhone on the go and get them transcribed by olmOCR-2 on a Windows PC, over Tailscale.
The server listens on the PC's Tailscale address, port 65030. Photos (JPEG, PNG, HEIC) and their text are saved to `C:\DATA\OCR\<date>\<time>.<ext>/.md`.
OCR runs with the official [`olmocr`](https://github.com/allenai/olmocr) pipeline on vLLM inside WSL2 Ubuntu.

vLLM starts on the first photo (about 2 min; the very first start ever compiles kernels and can take up to 8 min).
After that a page takes 20-60 s depending on how much is written. vLLM stops after 15 idle minutes to free the GPU.

## Use

    start-server.bat

The console prints the address. In Safari on the phone, open `http://<PC Tailscale hostname>:65030/`.
Pick one or more photos and tap Transcribe. The page reloads with the new transcriptions at the top of the list.
Safari's "not secure" warning is expected: the page is plain HTTP, but Tailscale encrypts the traffic.

Batch a folder on the PC (`C:\scans\letters` -> `C:\scans\letters_text\*.md`). This reuses the server's vLLM if it is up:

    ocr-folder.bat C:\scans\letters

Optional iPhone Shortcut: **Take Photo** -> **Get Contents of URL** (`http://<PC Tailscale hostname>:65030/ocr`, Method `POST`, Request Body `File` = Photo) -> **Quick Look** or **Copy to Clipboard**.

## Setup on a new machine

Tested with Windows 11, WSL 2.7.3, Ubuntu 26.04, NVIDIA driver 616.56, RTX 4090 (24 GB). olmocr needs an NVIDIA GPU with at least 12 GB VRAM and about 30 GB of disk.

1. **WSL2 + Ubuntu** (admin PowerShell): `wsl --install -d Ubuntu`. The distro must be named `Ubuntu` (or change `DISTRO` in `server.py` and `-d Ubuntu` in `ocr-folder.bat`).
   Install only the Windows NVIDIA driver; WSL gets CUDA from it. Check with `wsl -d Ubuntu -- nvidia-smi`.

2. **Mirrored networking.** Create `%USERPROFILE%\.wslconfig`:

       [wsl2]
       networkingMode=mirrored

   Then run `wsl --shutdown`. This applies to every WSL distro. With the default NAT mode WSL had no internet on the tested machine (Tailscale/VPN adapters present).

3. **System packages and uv** (in Ubuntu):

       sudo apt-get update && sudo apt-get install -y poppler-utils curl
       curl -LsSf https://astral.sh/uv/install.sh | sh

4. **Python environment** (in Ubuntu, new shell so `uv` is on PATH):

       uv venv ~/olmocr-venv --python 3.11
       uv pip install --python ~/olmocr-venv "olmocr[gpu]==0.4.27" img2pdf==0.6.3 pillow-heif==1.9.0 \
           --extra-index-url https://download.pytorch.org/whl/cu128 --index-strategy unsafe-best-match

   This resolved to torch 2.9.0+cu128, vllm 0.11.2 and transformers 4.57.3. `img2pdf` is required for image inputs but is not pulled in by `olmocr[gpu]`.

5. **Model** (about 10 GB; must be on the Linux filesystem, not `/mnt/c`):

       ~/olmocr-venv/bin/hf download allenai/olmOCR-2-7B-1025-FP8 --local-dir ~/models/olmOCR-2-7B-1025-FP8

6. **Windows side:**
   - Python 3.12 with the `py` launcher (standard python.org installer). No packages needed.
   - Tailscale on the PC and the phone, same tailnet, MagicDNS on (the default).
   - Firewall rule (admin PowerShell):

         New-NetFirewallRule -DisplayName "olmocr-server (Tailscale)" -Direction Inbound -Protocol TCP -LocalPort 65030 -InterfaceAlias Tailscale -Action Allow

7. **Get the code** anywhere, e.g. `C:\DATA\SOURCE\olmocr-server`. The scripts find each other relative to the repo.

8. **Verify:** put a photo of some handwriting in a folder and run `ocr-folder.bat <folder>`. Expect `starting vLLM`, `vLLM ready`, then `wrote 1 of 1 files`.
   Then run `start-server.bat` and open the printed address on the phone.

## Configuration

| Setting | Where |
|---|---|
| Port `65030`, output folder `C:\DATA\OCR`, idle timeout, WSL distro, Tailscale CLI path | top of `server.py` |
| venv `~/olmocr-venv`, model path, vLLM address `127.0.0.2:30025` | `wsl/vllm.sh`, `wsl/ocr.sh`, `wsl/ocr-folder.sh` |

## Files

- `server.py`: Windows HTTP server: upload page (`GET /`, `POST /upload`), Shortcut endpoint (`POST /ocr`), history and photo views. Starts and stops vLLM.
- `start-server.bat`: runs `server.py`.
- `ocr-folder.bat` -> `wsl/ocr-folder.sh`: batch a folder; starts vLLM for the run if the server isn't running it.
- `wsl/vllm.sh`: runs vLLM in the foreground (`vllm.sh stop` stops it).
- `wsl/ocr.sh`: prepares images and runs `olmocr.pipeline` against that vLLM.

## Notes and troubleshooting

- **GPU memory:** `wsl/vllm.sh` uses `--gpu-memory-utilization 0.75` (18 GB of a 24 GB card). vLLM's default of 0.9, plus what Windows uses, overcommits VRAM; the driver then spills to system RAM without an error and decoding gets about 5x slower. Pick a value so that vLLM plus the VRAM in use before it starts stays under the card's total. If vLLM fails to start, close other GPU-heavy apps (e.g. ComfyUI). Log: `/tmp/olmocr-vllm.log` in WSL.
- **"Tailscale is not running":** start Tailscale. The server binds to the Tailscale IP, so it can't start without it.
- **Image handling:** `wsl/ocr.sh` converts HEIC and multi-frame images to a single-frame JPEG first. olmocr only accepts PNG/JPEG, and its `img2pdf` step turns every frame of an iPhone MPO JPEG (photo + HDR gain map) into its own page, which would transcribe the photo twice.
- **Why 127.0.0.2:** mirrored networking routes 127.0.0.1 TCP through Windows, which drops the connections. That is also why the pipeline's built-in vLLM launch (hardcoded `localhost`) hangs, so the scripts start vLLM themselves and pass `--server`.
- **Access:** there is no login. Any device on the tailnet can use the server; restrict port 65030 with Tailscale ACLs if the tailnet is shared.
- **Not automated:** the server doesn't start at logon. Use Task Scheduler with `start-server.bat` if wanted.
