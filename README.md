# YouTube Downloader

A small Flask app wrapping yt-dlp: paste a video or playlist link, pick quality
or audio-only (mp3), and it downloads with live progress. Accounts are required
(email + password, bcrypt-hashed).

## Run locally

    python -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    python app.py

Open http://127.0.0.1:5077, create an account, paste a link.

Files land in `~/Downloads` by default. Override with `YT_DOWNLOAD_DIR`.

## Deploy on Railway

1. Push this folder to a repo and create a Railway service from it.
   `Procfile` and `railway.json` set the gunicorn start command and the
   `/healthz` health check.
2. Add a Volume, mount it at `/data`, and set `DATA_DIR=/data`.
   Downloads go to `/data/downloads` and the user database to `/data/ytdl_users.db`.
   Without a volume, accounts and downloads are lost on every redeploy.
3. Set `SECRET_KEY` to a long random string (sessions break without it across
   restarts). Generate one with: `python -c "import secrets; print(secrets.token_hex(32))"`
4. Railway provides HTTPS; the session cookie is marked secure automatically
   when `RAILWAY_ENVIRONMENT` is set.

Variables: `PORT` (set by Railway), `DATA_DIR` (optional), `SECRET_KEY` (recommended),
`YT_DOWNLOAD_DIR` (optional override), `YTDLP_COOKIES` (optional).

`YTDLP_COOKIES` fixes YouTube's "confirm you're not a bot" block that hits
datacenter IPs. Set it to either a path to a Netscape cookies.txt file or the
raw cookie text. Export cookies from youtube.com while logged in (e.g. the
"Get cookies.txt LOCALLY" browser extension), then paste the contents as the
Railway variable value.

## Notes

- One gunicorn worker: download jobs live in per-process memory, so multiple
  workers would split the job list. Keep `--workers 1`.
- ffmpeg must be available for mp3 extraction and video+audio merging.
  Railway's Nixpacks/railpack builds include it if you add an
  `apt.txt`/`nixpacks.toml` with ffmpeg, or use a Dockerfile.