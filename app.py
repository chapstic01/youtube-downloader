import os
import re
import threading
import uuid
from pathlib import Path

import yt_dlp
from flask import Flask, jsonify, render_template, request
from flask_bcrypt import Bcrypt
from flask_login import (
    LoginManager, UserMixin, current_user, login_required,
    login_user, logout_user,
)

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get(
    "SECRET_KEY", os.urandom(32).hex()
)
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("RAILWAY_ENVIRONMENT") is not None

bcrypt = Bcrypt(app)
login_manager = LoginManager(app)

DOWNLOAD_DIR = Path(
    os.environ.get("YT_DOWNLOAD_DIR")
    or (os.environ.get("DATA_DIR") and os.path.join(os.environ["DATA_DIR"], "downloads"))
    or Path.home() / "Downloads"
).expanduser()
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = Path(os.environ.get("YT_DB", DOWNLOAD_DIR.parent / "ytdl_users.db"))

import sqlite3

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS users ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "email TEXT UNIQUE NOT NULL,"
        "pw_hash TEXT NOT NULL)"
    )
    return conn


class User(UserMixin):
    def __init__(self, id, email):
        self.id = id
        self.email = email


@login_manager.user_loader
def load_user(uid):
    conn = db()
    row = conn.execute("SELECT id, email FROM users WHERE id=?", (uid,)).fetchone()
    conn.close()
    return User(row[0], row[1]) if row else None


JOBS = {}
LOCK = threading.Lock()


def fmt_speed(bps):
    if not bps:
        return ""
    for unit in ("B/s", "KiB/s", "MiB/s", "GiB/s"):
        if bps < 1024:
            return f"{bps:.1f} {unit}"
        bps /= 1024
    return f"{bps:.1f} TiB/s"


def fmt_eta(seconds):
    if seconds is None:
        return ""
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60}s"
    return f"{seconds // 3600}h {(seconds % 3600) // 60}m"


def base_opts():
    opts = {
        "noplaylist": False,
        "quiet": True,
        "no_warnings": True,
        "outtmpl": str(DOWNLOAD_DIR / "%(title)s [%(id)s].%(ext)s"),
        "extractor_args": {
            "youtube": {
                "player_client": ["tv", "android_vr", "mweb", "web"],
            }
        },
    }
    cookies = os.environ.get("YTDLP_COOKIES", "").strip()
    if cookies:
        path = Path(cookies)
        if path.exists():
            opts["cookiefile"] = str(path)
        else:
            cookie_path = DOWNLOAD_DIR / "cookies.txt"
            cookie_path.write_text(cookies)
            opts["cookiefile"] = str(cookie_path)
    return opts


@app.route("/healthz")
def healthz():
    return jsonify({"ok": True})


@app.route("/")
def index():
    return render_template("index.html")


@app.post("/api/register")
def register():
    body = request.json or {}
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""
    if not email or "@" not in email:
        return jsonify({"error": "Enter a valid email"}), 400
    if len(password) < 8:
        return jsonify({"error": "Password needs 8+ characters"}), 400
    conn = db()
    try:
        conn.execute(
            "INSERT INTO users (email, pw_hash) VALUES (?, ?)",
            (email, bcrypt.generate_password_hash(password).decode()),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({"error": "That email is already registered"}), 409
    conn.close()
    return jsonify({"ok": True})


@app.post("/api/login")
def login():
    body = request.json or {}
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""
    conn = db()
    row = conn.execute(
        "SELECT id, email, pw_hash FROM users WHERE email=?", (email,)
    ).fetchone()
    conn.close()
    if not row or not bcrypt.check_password_hash(row[2], password):
        return jsonify({"error": "Wrong email or password"}), 401
    login_user(User(row[0], row[1]))
    return jsonify({"ok": True})


@app.post("/api/logout")
@login_required
def logout():
    logout_user()
    return jsonify({"ok": True})


@app.post("/api/info")
@login_required
def info():
    url = (request.json or {}).get("url", "").strip()
    if not url:
        return jsonify({"error": "No URL given"}), 400
    opts = base_opts()
    opts["extract_flat"] = True
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            data = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as e:
        return jsonify({"error": str(e)}), 422

    if data.get("_type") == "playlist":
        entries = data.get("entries") or []
        return jsonify({
            "kind": "playlist",
            "title": data.get("title") or url,
            "count": len(entries),
            "thumbnail": data.get("thumbnail"),
        })

    heights = sorted({
        f.get("height") for f in data.get("formats", [])
        if f.get("height") and f.get("vcodec") not in (None, "none")
    }, reverse=True)
    return jsonify({
        "kind": "video",
        "title": data.get("title"),
        "uploader": data.get("uploader"),
        "duration": data.get("duration"),
        "thumbnail": data.get("thumbnail"),
        "heights": heights,
    })


@app.post("/api/download")
@login_required
def download():
    body = request.json or {}
    url = (body.get("url") or "").strip()
    if not url:
        return jsonify({"error": "No URL given"}), 400

    audio = bool(body.get("audio"))
    quality = body.get("quality")
    job_id = uuid.uuid4().hex[:12]

    opts = base_opts()
    if audio:
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": body.get("codec", "mp3"),
            "preferredquality": "192",
        }]
    else:
        if quality and quality != "best":
            opts["format"] = (
                f"bestvideo[height<={quality}]+bestaudio/"
                f"best[height<={quality}]/best"
            )
        else:
            opts["format"] = "bestvideo+bestaudio/best"
        opts["merge_output_format"] = "mp4"

    job = {"id": job_id, "url": url, "status": "queued", "percent": 0.0,
           "speed": "", "eta": "", "title": "", "filename": "", "error": "",
           "items_total": 0}
    with LOCK:
        JOBS[job_id] = job

    def hook(d):
        if d["status"] == "downloading":
            job["status"] = "downloading"
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            job["percent"] = round(done * 100 / total, 1) if total else 0.0
            job["speed"] = fmt_speed(d.get("speed"))
            job["eta"] = fmt_eta(d.get("eta"))
            job["title"] = (d.get("info") or {}).get("title") or job["title"]
        elif d["status"] == "finished":
            job["percent"] = 100.0

    def pp_hook(d):
        info = d.get("postinfo") or {}
        if info.get("filepath"):
            job["filename"] = info["filepath"]

    def run():
        opts["progress_hooks"] = [hook]
        opts["postprocessor_hooks"] = [pp_hook]
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                data = ydl.extract_info(url, download=True)
                if data:
                    job["title"] = job["title"] or data.get("title") or ""
                    if data.get("_type") == "playlist":
                        job["items_total"] = len(data.get("entries") or [])
            job["status"] = "done"
            job["percent"] = 100.0
        except Exception as e:
            job["status"] = "error"
            job["error"] = str(e)

    threading.Thread(target=run, daemon=True).start()
    return jsonify({"id": job_id})


@app.get("/api/jobs")
@login_required
def jobs():
    with LOCK:
        return jsonify(list(JOBS.values()))


@app.get("/api/jobs/<job_id>")
@login_required
def job(job_id):
    with LOCK:
        j = JOBS.get(job_id)
    if not j:
        return jsonify({"error": "Unknown job"}), 404
    return jsonify(j)


if __name__ == "__main__":
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", 5077)), debug=False)