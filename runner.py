import os
import subprocess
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


def run_bunkr():
    repo_dir = Path("/tmp/BunkrDownloader")
    cmd = [
        "python3",
        "downloader.py",
        TARGET,
        "--custom-path",
        str(OUT_DIR),
        "--disable-ui",
    ]
    proc = subprocess.run(cmd, cwd=repo_dir, text=True)
    return proc.returncode


def run_otro():
    # Aquí irá tu segundo script cuando lo agregues
    out_file = OUT_DIR / "resultado.txt"
    out_file.write_text(f"Tarea 'otro' ejecutada con: {TARGET}\n", encoding="utf-8")
    return 0


if TASK == "bunkr":
    code = run_bunkr()
elif TASK == "otro":
    code = run_otro()
else:
    raise ValueError(f"Tarea desconocida: {TASK}")

files = sorted([p for p in OUT_DIR.rglob("*") if p.is_file()])

with Client("tg_runner", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN) as app:
    if not files:
        app.send_message(CHAT_ID, f"⚠️ Tarea `{TASK}` terminó (código {code}) sin archivos en {OUT_DIR}.")
    else:
        for f in files:
            size_mb = f.stat().st_size / (1024 * 1024)
            if size_mb > 1950:
                app.send_message(CHAT_ID, f"⚠️ Omitido por tamaño ({size_mb:.1f} MB): {f.name}")
                continue
            app.send_document(CHAT_ID, str(f), caption=f"✅ {f.name} ({size_mb:.1f} MB)")
