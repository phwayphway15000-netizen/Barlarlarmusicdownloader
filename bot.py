import os, re, asyncio, logging, tempfile, shutil, html as htmlmod
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, KeyboardButton, WebAppInfo
from telegram.constants import ParseMode
from telegram.error import NetworkError, TimedOut
from telegram.ext import Application, MessageHandler, CommandHandler, ContextTypes, filters

from downloader import extract
from analyzer import analyze
from library import (add_track, recent_tracks, save_chat, chat_history,
                     user_stats, touch_user, allowed, incr_dl, is_admin,
                     check_limit, bump_usage, limits_for)
from ai_chat import chat as ai_chat

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("barlarlar")
TOKEN = os.environ["BOT_TOKEN"]
URL_RE = re.compile(r'https?://\S+')

# Persistent keyboard: button labels map to commands/text
KB_LABELS = {"🎛 Recent": "/recent", "📊 Stats": "/stats", "🤖 Ask AI": "/ask", "🎧 DJ Sets": "/djsets"}
MAIN_KB = ReplyKeyboardMarkup(
    [[KeyboardButton("🎛 Recent"), KeyboardButton("📊 Stats")],
     [KeyboardButton("🤖 Ask AI"), KeyboardButton("🎧 DJ Sets")]],
    resize_keyboard=True, is_persistent=True, one_time_keyboard=False)

# Inline Mini App launcher (goes below messages)
APP_KB = InlineKeyboardMarkup([[InlineKeyboardButton("🎛 Open DJ Sets", web_app=WebAppInfo(url="https://barlarlar.askyjh.online/app"))]])

# Admin launcher — only shown to ids in subadmins / ADMIN_TG_ID
ADMIN_KB = InlineKeyboardMarkup([[InlineKeyboardButton("🛡 Admin Dashboard", web_app=WebAppInfo(url="https://barlarlar.askyjh.online/admin"))]])

WELCOME = """🎧 *Barlalar Music Downloader*
Send me any public link — YouTube, SoundCloud, Spotify, TikTok, Instagram, 171mix, BaiduDJ and more — and I'll return a DJ-ready 320kbps mp3 with *BPM, Key (Camelot) and Energy* analyzed.

Or use the buttons below / just type a DJ question and I'll answer it. 🎛"""

def _energy_bar(e):
    """e is 0-10 → bar of 10 + %"""
    if e is None: return "–"
    pct = int(round(e * 10))
    filled = int(round(e))
    return "▰" * filled + "▱" * (10 - filled) + f" {pct}%"

def _dur(s):
    if not s: return "–"
    s = int(s); return f"{s//60}:{s%60:02d}"

def fmt_caption(d, meta):
    """Clean DJ card (HTML): title, artist, then tagged stats + energy bar."""
    cap = f"🎧 <b>{htmlmod.escape(d['title'][:90])}</b>\n"
    if d.get("artist"):
        cap += f"<i>{htmlmod.escape(str(d['artist'])[:60])}</i>\n"
    cap += "──────────────\n"
    row = []
    if meta.get("camelot"): row.append(f"🎵 <code>{htmlmod.escape(meta['camelot'])}</code>")
    if meta.get("bpm"):     row.append(f"⏱ <code>{meta['bpm']} BPM</code>")
    if d.get("duration"):   row.append(f"⌛ <code>{_dur(d['duration'])}</code>")
    cap += "  ".join(row) + "\n"
    if meta.get("energy") is not None:
        cap += f"⚡ Energy <code>{_energy_bar(meta['energy'])}</code>\n"
    kbps = int(d.get("abr") or 0)
    if kbps:
        cap += f"🎚 <code>{kbps} kbps</code>"
    if meta.get("key"):
        cap += f"  🎼 Key <code>{htmlmod.escape(meta['key'])}</code>"
    cap += f"\n🔗 <code>{htmlmod.escape(d.get('site',''))}</code>"
    return cap

async def guard(update):
    """Register user + enforce subscription/ban gate. Returns True if allowed."""
    u = update.effective_user
    touch_user(u)
    if not allowed(u.id):
        await update.effective_message.reply_text("🚫 Your access is restricted or your plan expired. Contact the admin.")
        return False
    return True

async def handle_link(update: Update, ctx):
    if not await guard(update): return
    ok, used, lim = check_limit(update.effective_user.id, "dl")
    if not ok:
        return await update.effective_message.reply_text(
            f"🚫 Download limit reached — {used}/{lim} today.\n"
            f"Upgrade to <b>Pro</b> for higher limits, or try again tomorrow.",
            parse_mode=ParseMode.HTML)
    msg = update.effective_message
    url = URL_RE.search(msg.text).group(0).rstrip(".,)")

    async def safe_edit(text):
        """Cosmetic status edit — never let it kill the download pipeline."""
        try:
            await status.edit_text(text, parse_mode=ParseMode.HTML)
        except (NetworkError, TimedOut) as e:
            log.warning("status edit failed (non-fatal): %s", type(e).__name__)

    status = await msg.reply_text("⏬ Downloading…")
    tmpd = tempfile.mkdtemp(prefix="bl_")
    try:
        info = await asyncio.to_thread(extract, url, tmpd)
        bump_usage(update.effective_user.id, "dl")
        await safe_edit("🎛 Analyzing BPM / Key / Energy…")
        meta = await asyncio.to_thread(analyze, info["filepath"])
        info["source_url"] = url
        tid = add_track(update.effective_user.id, update.effective_user.username or "", info, meta)
        incr_dl(update.effective_user.id)
        cap = fmt_caption(info, meta)
        thumb = info.get("thumbnail") if isinstance(info.get("thumbnail"), str) and info["thumbnail"].startswith("http") else None
        # retry the upload — VPS upload path to Telegram is flaky (ReadError mid-stream)
        sent = None
        for attempt in range(3):
            try:
                with open(info["filepath"], "rb") as f:
                    sent = await msg.reply_audio(audio=f, caption=cap, parse_mode=ParseMode.HTML,
                                                 filename=os.path.basename(info["filepath"]),
                                                 thumbnail=thumb, reply_markup=APP_KB)
                break
            except (NetworkError, TimedOut) as e:
                if attempt == 2:
                    raise
                log.warning("audio upload attempt %d failed (%s), retrying", attempt + 1, type(e).__name__)
                await asyncio.sleep(2 * (attempt + 1))
        try: await status.delete()
        except (NetworkError, TimedOut): pass
        # cleanup
        try: shutil.rmtree(tmpd, ignore_errors=True)
        except Exception: pass
        os.remove(info["filepath"]) if os.path.exists(info["filepath"]) and info["filepath"].startswith(tmpd) else None
    except Exception as e:
        log.exception("download failed")
        await status.edit_text(f"❌ Failed: <code>{htmlmod.escape(str(e)[:300])}</code>", parse_mode=ParseMode.HTML)
        shutil.rmtree(tmpd, ignore_errors=True)

async def handle_text(update: Update, ctx):
    text = update.effective_message.text or ""
    # keyboard buttons
    if text in KB_LABELS:
        cmd = KB_LABELS[text]
        if cmd == "/ask":
            return await update.effective_message.reply_text("🤖 Type your DJ question and I'll answer it (e.g. \"what keys mix with 8A?\")", reply_markup=MAIN_KB)
        if cmd == "/recent": return await cmd_recent(update, ctx)
        if cmd == "/stats": return await cmd_stats(update, ctx)
        if cmd == "/djsets": return await cmd_djsets(update, ctx)
        if cmd == "/start": return await cmd_start(update, ctx)
    if URL_RE.search(text):
        return await handle_link(update, ctx)
    # treat free text as AI chat
    await handle_ask(update, ctx, question=text)

async def handle_ask(update: Update, ctx, question=None):
    if not await guard(update): return
    ok, used, lim = check_limit(update.effective_user.id, "ai")
    if not ok:
        return await update.effective_message.reply_text(
            f"🚫 AI limit reached — {used}/{lim} today. Upgrade to Pro or try again tomorrow.")
    msg = update.effective_message
    if question is None:
        question = (msg.text or "").split(" ", 1)[-1] if " " in msg.text else ""
    if not question:
        return await msg.reply_text("Usage: /ask <your DJ question>")
    save_chat(update.effective_user.id, "user", question)
    thinking = await msg.reply_text("🤔 Thinking…")
    try:
        lib = recent_tracks(update.effective_user.id, 50)
        hist = chat_history(update.effective_user.id)
        ans = await asyncio.to_thread(ai_chat, question, lib, hist)
        bump_usage(update.effective_user.id, "ai")
        save_chat(update.effective_user.id, "assistant", ans)
        # chunk long answers
        for i in range(0, len(ans), 3900):
            await msg.reply_text(ans[i:i+3900])
    except Exception as e:
        log.exception("ai failed")
        await msg.reply_text(f"❌ AI error: {str(e)[:200]}")
    finally:
        try: await thinking.delete()
        except Exception: pass

async def cmd_recent(update: Update, ctx):
    rows = recent_tracks(update.effective_user.id, 10)
    if not rows: return await update.effective_message.reply_text("No downloads yet.")
    lines = [f"{i+1}. <b>{htmlmod.escape(r['title'][:50])}</b>\n    🎵 {r.get('camelot','–')} • ⏱ {r.get('bpm','–')} • {_energy_bar(r.get('energy'))}" for i,r in enumerate(rows)]
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)

async def cmd_stats(update: Update, ctx):
    n = user_stats(update.effective_user.id)
    await update.effective_message.reply_text(f"📊 You've downloaded {n} track(s).")

async def cmd_start(update: Update, ctx):
    await update.effective_message.reply_text(WELCOME, parse_mode=ParseMode.MARKDOWN, reply_markup=MAIN_KB)
    await update.effective_message.reply_text("🎛 *DJ Sets* — build Camelot-compatible sets from your downloads, export to Rekordbox/Serato",
                                            parse_mode=ParseMode.MARKDOWN, reply_markup=APP_KB)
    if is_admin(update.effective_user.id):
        await update.effective_message.reply_text("🛡 *Admin* — users, sub-admins, broadcast, cron ads",
                                                  parse_mode=ParseMode.MARKDOWN, reply_markup=ADMIN_KB)

async def cmd_admin(update: Update, ctx):
    if not is_admin(update.effective_user.id):
        return await update.effective_message.reply_text("🚫 Admin only.")
    await update.effective_message.reply_text("🛡 *Admin Dashboard* — user control, sub-admins, broadcast, cron ads",
                                              parse_mode=ParseMode.MARKDOWN, reply_markup=ADMIN_KB)

async def cmd_djsets(update: Update, ctx):
    await update.effective_message.reply_text("🎛 *Open DJ Sets* — set builder, AI suggestions, Rekordbox/Serato export",
                                            parse_mode=ParseMode.MARKDOWN, reply_markup=APP_KB)

def main():
    app = (Application.builder()
           .token(TOKEN)
           .concurrent_updates(True)
           # lossy VPS->Telegram path: raise all httpx timeouts well above PTB's 5s defaults
           .get_updates_connect_timeout(30)
           .get_updates_read_timeout(30)
           .get_updates_write_timeout(30)
           .get_updates_pool_timeout(30)
           .connect_timeout(30)
           .read_timeout(60)
           .write_timeout(120)   # file uploads need much longer than the 5s default
           .pool_timeout(30)
           .media_write_timeout(120)
           .build())
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("ask", handle_ask))
    app.add_handler(CommandHandler("recent", cmd_recent))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("djsets", cmd_djsets))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    log.info("Bot starting")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
