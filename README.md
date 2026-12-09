# Barlarlar Music Downloader

Telegram music downloader bot with web API and Telegram Mini App.

- `bot.py` — main Telegram bot
- `downloader.py` — download engine (yt-dlp)
- `library.py` — music library (SQLite)
- `webapi.py` — web API (FastAPI, port 8090)
- `miniapp_api.py` — Mini App API (FastAPI, port 8091)
- `ai_chat.py`, `analyzer.py` — AI chat / audio analysis
- `admin_app.html`, `dashboard.html`, `miniapp.html` — web UIs

## Setup
1. Copy `.env.example` to `.env` and fill in your own values (never commit `.env`).
2. `pip install -r requirements.txt`
3. Run `python bot.py`

Live deployment runs on the VPS under systemd: `barlarlar.service`, `barlarlar-web.service`, `barlarlar-miniapp.service`.
