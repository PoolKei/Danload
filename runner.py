import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from pyrogram import Client

TASK = os.environ["TASK_NAME"]
TARGET = os.environ["TARGET_INPUT"]

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
BOT_TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = int(os.environ["TELEGRAM_CHAT_ID"])

OUT_DIR = Path("/tmp/output")
OUT_DIR.mkdir(parents=True, exist_ok=True)

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v"}
last_up_edit = 0.0
last_up_text = ""


def bar(pct: float, width: int = 12) -> str:
    pct = max(0.0, min(100.0, pct))
    filled = int(round((pct / 100.0) * width))
    return "█" * filled + "░" * (width - filled)


def fmt_size(num_bytes: int) -> str:
    mb = num_bytes / (1024 * 1024)
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.1f} MB"


def get_video_meta(path: Path) -> tuple[int, int, int]:
    if not shutil.which("ffprobe"):
        return 0, 0, 0
    try:
        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height:format=duration",
            "-of",
            "json",
            str(path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        data = json.loads(res.stdout or "{}")
        streams = data.get("streams") or []
        width = int(streams[0].get("width") or 0) if streams else 0
        height = int(streams[0].get("height") or 0) if streams else 0
        duration = int(float((data.get("format") or {}).get("duration") or 0))
        return duration, width, height
    except Exception:
        return 0, 0, 0


def make_video_thumb(video_path: Path, duration: int) -> Path | None:
    if not shutil.which("ffmpeg"):
        return None
    thumb_path = OUT_DIR / f"{video_path.stem}_thumb.jpg"
    seek_sec = max(1, min(duration // 10 if duration > 0 else 2, 10))
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        str(seek_sec),
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-vf",
        "scale=320:-2:force_original_aspect_ratio=decrease",
        "-q:v",
        "4",
        str(thumb_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if res.returncode == 0 and thumb_path.exists() and thumb_path.stat().st_size > 0:
        return thumb_path
    thumb_path.unlink(missing_ok=True)
    return None


def dir_bytes(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def run_bunkr_with_progress(app: Client, status_msg):
    repo_dir = Path("/tmp/BunkrDownloader")
    cmd = [
        "python3",
        "downloader.py",
        TARGET,
        "--custom-path",
        str(OUT_DIR),
        "--disable-ui",
    ]
    proc = subprocess.Popen(
        cmd,
        cwd=repo_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    last_edit = 0.0
    last_text = ""
    lines = []

    while proc.poll() is None:
        if proc.stdout:
            line = proc.stdout.readline()
            if line:
                lines.append(line.strip())

        now = time.monotonic()
        if now - last_edit >= 4.0:
            downloaded = dir_bytes(OUT_DIR)
            tail = lines[-1][:90] if lines else "descargando..."
            text = (
                f"⬇️ **Descargando (`bunkr`)**\n"
                f"`{bar(50)}` (en curso)\n"
                f"Descargado en disco: **{fmt_size(downloaded)}**\n"
                f"`{tail}`"
            )
            if text != last_text:
                try:
                    status_msg = app.edit_message_text(CHAT_ID, status_msg.id, text)
                    last_text = text
                except Exception:
                    pass
            last_edit = now

    if proc.stdout:
        for line in proc.stdout:
            lines.append(line.strip())

    if lines:
        print("\n".join(lines[-100:]))
    return proc.returncode, status_msg

def run_direct(app: Client, status_msg):
    app.edit_message_text(CHAT_ID, status_msg.id, "⬇️ Descargando enlace directo...")
    cmd = ["curl", "-L", "--fail", "--silent", "--show-error", "-A", "Mozilla/5.0", "-J", "-O", TARGET]
    res = subprocess.run(cmd, cwd=OUT_DIR, capture_output=True, text=True)
    if res.returncode != 0:
        print(res.stderr)
    return res.returncode

def run_otro():
    out_file = OUT_DIR / "resultado.txt"
    out_file.write_text(f"Tarea 'otro' ejecutada con: {TARGET}\n", encoding="utf-8")
    return 0


with Client("tg_runner", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN) as app:
    status_msg = app.send_message(CHAT_ID, f"⏳ Iniciando `{TASK}`...")

    if TASK == "bunkr":
        code, status_msg = run_bunkr_with_progress(app, status_msg)
    elif TASK == "direct":
        code = run_direct(app, status_msg)
    elif TASK == "otro":
        code = run_otro()
    else:
        code = 1
        app.edit_message_text(CHAT_ID, status_msg.id, f"❌ Tarea desconocida: `{TASK}`")

    files = sorted([p for p in OUT_DIR.rglob("*") if p.is_file() and not p.name.endswith("_thumb.jpg")])

    if not files:
        app.edit_message_text(
            CHAT_ID,
            status_msg.id,
            f"⚠️ Tarea `{TASK}` terminó (código {code}) sin archivos en `{OUT_DIR}`.",
        )
    else:
        app.edit_message_text(
            CHAT_ID,
            status_msg.id,
            f"📦 Descarga lista ({len(files)} archivo(s)). Subiendo a Telegram...",
        )

        for idx, f in enumerate(files, start=1):
            size_bytes = f.stat().st_size
            size_mb = size_bytes / (1024 * 1024)
            if size_mb > 1950:
                app.send_message(CHAT_ID, f"⚠️ Omitido por tamaño ({fmt_size(size_bytes)}): `{f.name}`")
                f.unlink(missing_ok=True)
                continue

            last_up_edit = 0.0
            last_up_text = ""

            def on_progress(current: int, total: int):
                global last_up_edit, last_up_text
                if total <= 0:
                    return
                now = time.monotonic()
                pct = (current / total) * 100.0
                if now - last_up_edit >= 4.0 or current == total:
                    text = (
                        f"⬆️ **Subiendo ({idx}/{len(files)})**: `{f.name}`\n"
                        f"`{bar(pct)}` **{pct:.1f}%**\n"
                        f"{fmt_size(current)} / {fmt_size(total)}"
                    )
                    if text != last_up_text:
                        try:
                            app.edit_message_text(CHAT_ID, status_msg.id, text)
                            last_up_text = text
                        except Exception:
                            pass
                    last_up_edit = now

            caption = f"✅ `{f.name}` ({fmt_size(size_bytes)})"
            ext = f.suffix.lower()

            if ext in VIDEO_EXTS:
                duration, width, height = get_video_meta(f)
                thumb_path = make_video_thumb(f, duration)
                try:
                    app.send_video(
                        CHAT_ID,
                        video=str(f),
                        caption=caption,
                        duration=duration,
                        width=width,
                        height=height,
                        thumb=str(thumb_path) if thumb_path else None,
                        supports_streaming=True,
                        progress=on_progress,
                    )
                finally:
                    if thumb_path:
                        thumb_path.unlink(missing_ok=True)
            else:
                app.send_document(
                    CHAT_ID,
                    document=str(f),
                    caption=caption,
                    progress=on_progress,
                )

            f.unlink(missing_ok=True)

        shutil.rmtree(OUT_DIR, ignore_errors=True)
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        app.edit_message_text(CHAT_ID, status_msg.id, f"✅ Listo: se enviaron {len(files)} archivo(s).")
