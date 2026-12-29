import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from pyrogram import Client

TASK = os.environ["TASK_NAME"].strip().lower()
TARGET = os.environ["TARGET_INPUT"].strip()

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
BOT_TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = int(os.environ.get("CHAT_ID_INPUT") or os.environ["TELEGRAM_CHAT_ID"])

BATCH_ENABLED = os.environ.get("BATCH_ENABLED", "false").strip().lower() in ("1", "true", "yes")
try:
    BATCH_MAX_GB = float(os.environ.get("BATCH_MAX_GB", "0") or "0")
except ValueError:
    BATCH_MAX_GB = 0.0

MAX_FILE_MB = 1950.0
OUT_DIR = Path("/tmp/output")
OUT_DIR.mkdir(parents=True, exist_ok=True)

STATE_DIR = Path("/tmp/state")
STATE_DIR.mkdir(parents=True, exist_ok=True)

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


def state_file_for_target() -> Path:
    key = hashlib.sha256(f"{TASK}:{TARGET}".encode("utf-8")).hexdigest()[:16]
    return STATE_DIR / f"state_{key}.json"


def load_state() -> dict:
    sf = state_file_for_target()
    if sf.exists():
        try:
            return json.loads(sf.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"uploaded": [], "skipped": []}


def save_state(state: dict) -> None:
    sf = state_file_for_target()
    sf.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def parse_direct_urls(target: str) -> list[str]:
    tokens = [t.strip().strip(",") for t in re.split(r"[\s,\n]+", target) if t.strip()]
    return [t for t in tokens if t.startswith(("http://", "https://"))]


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


def clean_out_dir() -> None:
    shutil.rmtree(OUT_DIR, ignore_errors=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)


def run_bunkr_once(app: Client, status_msg, url: str, batch_label: str):
    repo_dir = Path("/tmp/BunkrDownloader")
    cmd = [
        "python3",
        "downloader.py",
        url,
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
                f"⬇️ **Descargando (`bunkr`)** {batch_label}\n"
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


def run_direct_url(url: str) -> int:
    cmd = ["curl", "-L", "--fail", "--silent", "--show-error", "-A", "Mozilla/5.0", "-J", "-O", url]
    res = subprocess.run(cmd, cwd=OUT_DIR, capture_output=True, text=True)
    if res.returncode != 0:
        print(res.stderr)
    return res.returncode


def build_batches(files: list[Path]) -> list[list[Path]]:
    if not BATCH_ENABLED:
        return [files] if files else []

    if BATCH_MAX_GB <= 0:
        # 1 archivo a la vez (-bl sin GB)
        return [[f] for f in files]

    max_bytes = int(BATCH_MAX_GB * 1024 * 1024 * 1024)
    batches: list[list[Path]] = []
    current: list[Path] = []
    current_bytes = 0

    for f in files:
        sz = f.stat().st_size
        if current and (current_bytes + sz > max_bytes):
            batches.append(current)
            current = [f]
            current_bytes = sz
        else:
            current.append(f)
            current_bytes += sz

    if current:
        batches.append(current)
    return batches


def upload_files(app: Client, status_msg, files: list[Path], state: dict, batch_label: str) -> tuple[int, object]:
    uploaded_set = set(state.get("uploaded", []))
    skipped_set = set(state.get("skipped", []))
    sent_count = 0

    for idx, f in enumerate(files, start=1):
        key = f"{f.name}:{f.stat().st_size}"
        if key in uploaded_set or f.name in skipped_set:
            f.unlink(missing_ok=True)
            continue

        size_bytes = f.stat().st_size
        size_mb = size_bytes / (1024 * 1024)
        if size_mb > MAX_FILE_MB:
            app.send_message(CHAT_ID, f"⚠️ Omitido por tamaño ({fmt_size(size_bytes)}): `{f.name}`")
            skipped_set.add(f.name)
            state["skipped"] = sorted(skipped_set)
            save_state(state)
            f.unlink(missing_ok=True)
            continue

        global last_up_edit, last_up_text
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
                    f"⬆️ **Subiendo ({idx}/{len(files)})** {batch_label}: `{f.name}`\n"
                    f"`{bar(pct)}` **{pct:.1f}%**\n"
                    f"{fmt_size(current)} / {fmt_size(total)}"
                )
                if text != last_up_text:
                    try:
                        status_msg_local = app.edit_message_text(CHAT_ID, status_msg.id, text)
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

        uploaded_set.add(key)
        state["uploaded"] = sorted(uploaded_set)
        save_state(state)
        sent_count += 1
        f.unlink(missing_ok=True)

    return sent_count, status_msg


with Client("tg_runner", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN) as app:
    mode_desc = f"batch ({BATCH_MAX_GB} GB)" if (BATCH_ENABLED and BATCH_MAX_GB > 0) else ("batch 1-a-1" if BATCH_ENABLED else "normal")
    status_msg = app.send_message(CHAT_ID, f"⏳ Iniciando `{TASK}` [{mode_desc}]...")
    state = load_state()
    total_sent = 0

    if TASK == "direct":
        urls = parse_direct_urls(TARGET)
        if not urls:
            app.edit_message_text(CHAT_ID, status_msg.id, "❌ No se encontraron URLs válidas en `TARGET_INPUT`.")
            raise SystemExit(1)

        uploaded_urls = set(state.get("uploaded_urls", []))
        pending_urls = [u for u in urls if u not in uploaded_urls]

        # Agrupar URLs en lotes si BATCH_ENABLED
        if BATCH_ENABLED and BATCH_MAX_GB <= 0:
            url_batches = [[u] for u in pending_urls]
        else:
            url_batches = [pending_urls] if pending_urls else []

        for b_idx, b_urls in enumerate(url_batches, start=1):
            batch_label = f"— Batch {b_idx}/{len(url_batches)}"
            for u in b_urls:
                clean_out_dir()
                app.edit_message_text(CHAT_ID, status_msg.id, f"⬇️ Descargando {batch_label}: `{u[:80]}`")
                code = run_direct_url(u)
                files = sorted([p for p in OUT_DIR.rglob("*") if p.is_file() and not p.name.endswith("_thumb.jpg")])
                if code != 0 or not files:
                    app.send_message(CHAT_ID, f"⚠️ Falló descarga directa: `{u}` (código {code})")
                    continue
                sent, status_msg = upload_files(app, status_msg, files, state, batch_label)
                total_sent += sent
                uploaded_urls.add(u)
                state["uploaded_urls"] = sorted(uploaded_urls)
                save_state(state)
                clean_out_dir()

    elif TASK == "bunkr":
        # En Bunkr, si -bl está activo, corremos por lotes limpiando disco tras cada subida
        urls = parse_direct_urls(TARGET) or [TARGET]
        uploaded_urls = set(state.get("uploaded_urls", []))
        pending_urls = [u for u in urls if u not in uploaded_urls]

        for idx, u in enumerate(pending_urls, start=1):
            batch_label = f"— Batch {idx}/{len(pending_urls)}" if BATCH_ENABLED else ""
            clean_out_dir()
            code, status_msg = run_bunkr_once(app, status_msg, u, batch_label)
            files = sorted([p for p in OUT_DIR.rglob("*") if p.is_file() and not p.name.endswith("_thumb.jpg")])
            if not files:
                app.send_message(CHAT_ID, f"⚠️ `bunkr` terminó (código {code}) sin archivos en `{OUT_DIR}`.")
                continue

            batches = build_batches(files)
            for sub_i, sub_files in enumerate(batches, start=1):
                sub_label = f"{batch_label} ({sub_i}/{len(batches)})" if BATCH_ENABLED else ""
                sent, status_msg = upload_files(app, status_msg, sub_files, state, sub_label)
                total_sent += sent

            uploaded_urls.add(u)
            state["uploaded_urls"] = sorted(uploaded_urls)
            save_state(state)
            clean_out_dir()

    elif TASK == "otro":
        clean_out_dir()
        out_file = OUT_DIR / "resultado.txt"
        out_file.write_text(f"Tarea 'otro' ejecutada con: {TARGET}\n", encoding="utf-8")
        sent, status_msg = upload_files(app, status_msg, [out_file], state, "")
        total_sent += sent
        clean_out_dir()
    else:
        app.edit_message_text(CHAT_ID, status_msg.id, f"❌ Tarea desconocida: `{TASK}`")
        raise SystemExit(1)

    clean_out_dir()
    app.edit_message_text(CHAT_ID, status_msg.id, f"✅ Listo: se enviaron {total_sent} archivo(s).")
