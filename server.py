"""Receive photos from the phone over Tailscale and transcribe them with olmOCR in WSL.

GET  /         upload page (multiple photos) and past transcriptions, updates itself while OCR runs
GET  /history  the transcription list fragment the page polls
POST /upload   multipart photos from the upload page; returns at once, OCR runs in the background
POST /ocr      one raw JPEG/PNG/HEIC body (iOS Shortcut); waits and returns the text
Photos and text are saved as C:\\DATA\\OCR\\<date>\\<time>.<ext> / .md
"""
import datetime
import html
import json
import logging
import queue
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote

PORT = 65030
OCR_ROOT = Path(r"C:\DATA\OCR")
IDLE_SECONDS = 15 * 60
DISTRO = "Ubuntu"
TAILSCALE = r"C:\Program Files\Tailscale\tailscale.exe"
HERE = Path(__file__).resolve().parent

HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}
CONTENT_TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".heic": "image/heic"}

log = logging.getLogger("olmocr-server")


def wsl_path(p):
    p = Path(p).resolve()
    return f"/mnt/{p.drive[0].lower()}{p.as_posix()[2:]}"


def wsl_script(name, *args):
    return ["wsl", "-d", DISTRO, "--", "bash", wsl_path(HERE / "wsl" / name), *args]


def image_ext(data):
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[4:8] == b"ftyp" and data[8:12] in HEIF_BRANDS:
        return ".heic"
    return None


def multipart_files(content_type, body):
    boundary = re.search(r'boundary="?([^";]+)', content_type).group(1).encode()
    files = []
    for part in body.split(b"--" + boundary)[1:-1]:
        headers, _, data = part.partition(b"\r\n\r\n")
        data = data[:-2]  # CRLF before the next boundary
        if b"filename=" in headers and data:
            files.append(data)
    return files


def save_images(datas):
    if not datas:
        raise ValueError("No photos received.")
    if any(image_ext(d) is None for d in datas):
        raise ValueError("Only JPEG, PNG and HEIC photos are supported.")
    now = datetime.datetime.now()
    day = OCR_ROOT / now.strftime("%Y-%m-%d")
    day.mkdir(parents=True, exist_ok=True)
    images = []
    for data in datas:
        stem, n = now.strftime("%H%M%S"), 1
        while list(day.glob(stem + ".*")):
            n += 1
            stem = f"{now:%H%M%S}-{n}"
        image = day / (stem + image_ext(data))
        image.write_bytes(data)
        images.append(image)
    log.info("received %d photo(s): %s", len(images), ", ".join(p.name for p in images))
    return images


class Vllm:
    """vLLM in WSL, started on the first photo and stopped after IDLE_SECONDS to give the VRAM back."""

    def __init__(self):
        self.proc = None
        self.last_used = 0.0
        self.lock = threading.Lock()

    def ocr(self, images):
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                log.info("starting vLLM")
                self.proc = subprocess.Popen(wsl_script("vllm.sh"), stdin=subprocess.DEVNULL)
            result = subprocess.run(wsl_script("ocr.sh", wsl_path(images[0].parent), *map(wsl_path, images)), capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.last_used = time.monotonic()
        if result.returncode != 0:
            raise RuntimeError("OCR failed:\n" + "\n".join((result.stdout + result.stderr).splitlines()[-15:]))

    def stop(self):
        if self.proc is not None:
            subprocess.run(wsl_script("vllm.sh", "stop"))
            self.proc.wait(timeout=120)
            self.proc = None

    def stop_when_idle(self):
        while True:
            time.sleep(30)
            with self.lock:
                if self.proc is not None and time.monotonic() - self.last_used > IDLE_SECONDS:
                    log.info("idle, stopping vLLM")
                    self.stop()


class Transcriber:
    """Runs OCR jobs on one background thread; jobs queued while one runs share the next pipeline run."""

    def __init__(self, vllm):
        self.vllm = vllm
        self.jobs = queue.Queue()
        self.pending = set()
        self.failed = {}

    def submit(self, images):
        done = threading.Event()
        self.pending.update(images)
        self.jobs.put((images, done))
        return done

    def run(self):
        while True:
            batch = [self.jobs.get()]
            while not self.jobs.empty():
                batch.append(self.jobs.get())
            images = [image for job, _ in batch for image in job]
            start = time.monotonic()
            try:
                self.vllm.ocr(images)
                log.info("transcribed %d photo(s) in %.0fs", len(images), time.monotonic() - start)
            except RuntimeError as e:
                log.error("%s", e)
                for image in images:
                    if not image.with_suffix(".md").exists():
                        self.failed[image] = str(e)
            self.pending.difference_update(images)
            for _, done in batch:
                done.set()


vllm = Vllm()
transcriber = Transcriber(vllm)

PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title><style>body{{font:17px -apple-system,sans-serif;margin:1em;max-width:50em}}
a{{color:inherit}} li{{margin:.7em 0}} pre{{white-space:pre-wrap;font:inherit}} img{{max-width:100%}}
small,.pending{{color:#888}} .failed{{color:#c33}} form{{margin:1em 0 2em}} input,button{{font:inherit;margin:.3em 0}}
button{{padding:.5em 1.5em}}</style><h2>{title}</h2>{body}"""

UPLOAD_PAGE = """<form id="f">
<input type="file" name="photos" accept="image/*,.heic,.heif" multiple required><br>
<button>Transcribe</button></form><p id="s"></p><div id="h">{history}</div>
<script>
const f = document.getElementById("f"), s = document.getElementById("s"), h = document.getElementById("h");
let polling = false;
async function refresh() {{
  h.innerHTML = await (await fetch("/history")).text();
  polling = !!h.querySelector(".pending");
  if (polling) setTimeout(refresh, 3000);
}}
f.onsubmit = async (e) => {{
  e.preventDefault();
  const button = f.querySelector("button");
  button.disabled = true;
  s.textContent = "Uploading...";
  try {{
    const r = await fetch("/upload", {{method: "POST", body: new FormData(f)}});
    s.textContent = r.ok ? "" : await r.text();
    if (r.ok) f.reset();
  }} catch (err) {{
    s.textContent = "Upload failed: " + err;
  }}
  button.disabled = false;
  if (!polling) refresh();
}};
if (h.querySelector(".pending")) refresh();
</script>"""


def history():
    items = []
    for image in sorted((p for p in OCR_ROOT.glob("*/*") if p.suffix in CONTENT_TYPES), key=lambda p: p.relative_to(OCR_ROOT).as_posix(), reverse=True):
        rel = image.relative_to(OCR_ROOT).with_suffix("").as_posix()
        md = image.with_suffix(".md")
        if image in transcriber.pending:
            items.append(f'<li class="pending">Transcribing... (up to a few minutes if the model has to start)<br><small>{rel}</small></li>')
        elif md.exists():
            first = next((line for line in md.read_text(encoding="utf-8").splitlines() if line.strip()), "")
            items.append(f'<li><a href="/view/{quote(rel)}.md">{html.escape(first[:100]) or "(empty)"}</a><br><small>{rel}</small></li>')
        elif image in transcriber.failed:
            items.append(f'<li class="failed">Failed<pre><small>{html.escape(transcriber.failed[image])}</small></pre><small>{rel}</small></li>')
        else:
            items.append(f'<li class="failed">Not transcribed<br><small>{rel}</small></li>')
    return "<h3>Transcriptions</h3><ul>" + "".join(items) + "</ul>" if items else ""


def resolve(rel):
    target = (OCR_ROOT / unquote(rel)).resolve()
    if target.is_relative_to(OCR_ROOT.resolve()) and target.is_file():
        return target
    return None


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body=b"", content_type="text/plain; charset=utf-8"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except ConnectionError:
            log.info("%s disconnected before the reply to %s", self.client_address[0], self.path)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/upload":
            try:
                images = save_images(multipart_files(self.headers.get("Content-Type", ""), body))
            except ValueError as e:
                return self.reply(415, str(e))
            transcriber.submit(images)
            return self.reply(204)
        if self.path == "/ocr":
            try:
                images = save_images([body])
            except ValueError as e:
                return self.reply(415, str(e))
            transcriber.submit(images).wait()
            if images[0] in transcriber.failed:
                return self.reply(500, transcriber.failed[images[0]])
            return self.reply(200, images[0].with_suffix(".md").read_text(encoding="utf-8"))
        self.send_error(404)

    def do_GET(self):
        if self.path == "/":
            return self.reply(200, PAGE.format(title="Transcribe notes", body=UPLOAD_PAGE.format(history=history())), "text/html; charset=utf-8")
        if self.path == "/history":
            return self.reply(200, history(), "text/html; charset=utf-8")
        if self.path.startswith("/view/"):
            md = resolve(self.path[len("/view/"):])
            if md is None or md.suffix != ".md":
                return self.send_error(404)
            rel = md.relative_to(OCR_ROOT.resolve()).as_posix()
            body = f'<p><a href="/">&larr; all</a></p><pre>{html.escape(md.read_text(encoding="utf-8"))}</pre>'
            for image in md.parent.glob(md.stem + ".*"):
                if image.suffix in CONTENT_TYPES:
                    body += f'<img src="/file/{quote(image.relative_to(OCR_ROOT.resolve()).as_posix())}">'
            return self.reply(200, PAGE.format(title=html.escape(rel[:-3]), body=body), "text/html; charset=utf-8")
        if self.path.startswith("/file/"):
            f = resolve(self.path[len("/file/"):])
            if f is None or f.suffix not in CONTENT_TYPES:
                return self.send_error(404)
            return self.reply(200, f.read_bytes(), CONTENT_TYPES[f.suffix])
        self.send_error(404)

    def log_message(self, format, *args):
        pass


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    OCR_ROOT.mkdir(parents=True, exist_ok=True)
    status = subprocess.run([TAILSCALE, "status", "--json"], capture_output=True, text=True)
    me = json.loads(status.stdout or "{}")
    if me.get("BackendState") != "Running":
        raise SystemExit("Tailscale is not running on this PC; start it and run again.")
    host = next(ip for ip in me["Self"]["TailscaleIPs"] if "." in ip)
    name = me["Self"]["DNSName"].rstrip(".")
    subprocess.run(wsl_script("vllm.sh", "stop"))
    threading.Thread(target=vllm.stop_when_idle, daemon=True).start()
    threading.Thread(target=transcriber.run, daemon=True).start()
    server = ThreadingHTTPServer((host, PORT), Handler)
    log.info("open http://%s:%d/ (or http://%s:%d/), Tailscale only; saving to %s", name.split(".")[0], PORT, name, PORT, OCR_ROOT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        with vllm.lock:
            vllm.stop()


if __name__ == "__main__":
    main()
