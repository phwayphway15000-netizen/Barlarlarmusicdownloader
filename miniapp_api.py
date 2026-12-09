import os, hmac, hashlib, json, sqlite3, urllib.parse, time, asyncio, threading, httpx
from fastapi import FastAPI, Request, Header, UploadFile, Form
from fastapi.responses import FileResponse, JSONResponse, HTMLResponse
from library import (user_tracks_full, tracks_by_ids, build_set, export_tracks, allowed,
                     is_admin, is_superadmin, list_subadmins, add_subadmin, del_subadmin,
                     cronjob_list, cronjob_add, cronjob_update, cronjob_del, cronjob_due,
                     set_plan, user_detail, touch_user, all_users, _conn,
                     all_limits, set_setting, set_user_limits, limits_for, _usage)

app = FastAPI()
DIR = os.path.dirname(__file__)
TOKEN = os.getenv("BOT_TOKEN", "")
UP = os.path.join(DIR, "uploads"); os.makedirs(UP, exist_ok=True)

def _verify_init_data(init: str):
    """Telegram WebApp initData HMAC check → user_id or None.
    secret = HMAC-SHA256(key='WebAppData', msg=BOT_TOKEN)
    check  = HMAC-SHA256(secret, sorted_k=v_pairs_joined_by_newline) == hash"""
    try:
        data = dict(urllib.parse.parse_qsl(init))
        check_hash = data.pop("hash", "")
        pairs = sorted(f"{k}={v}" for k, v in data.items())
        secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, "\n".join(pairs).encode(), hashlib.sha256).hexdigest()
        if calc != check_hash: return None
        return int(json.loads(data.get("user","{}"))["id"])
    except Exception:
        return None

def _uid(request: Request):
    init = request.headers.get("x-tg-init") or request.query_params.get("initData") or ""
    uid = _verify_init_data(init)
    if uid is not None: return uid
    # Dev-only fallback, DISABLED by default: set MINIAPP_DEV_UID_PARAM=1 in .env to
    # allow ?uid=<tg id> to impersonate any user without initData verification.
    # Never enable in production — anyone with the URL could read any library.
    if os.getenv("MINIAPP_DEV_UID_PARAM") == "1":
        u = urllib.parse.parse_qs(request.url.query).get("uid", [""])[0]
        if u.isdigit(): return int(u)
    return None

@app.get("/app")
def app_html():
    return FileResponse(os.path.join(DIR, "miniapp.html"))

@app.get("/assets/{name}")
def assets(name: str):
    """Static assets (logo, images). Whitelist safe names only."""
    if not name.replace(".","").replace("_","").replace("-","").isalnum():
        return JSONResponse({"error":"bad name"},400)
    p = os.path.join(DIR, "assets", name)
    return FileResponse(p) if os.path.exists(p) else JSONResponse({"error":"not found"},404)

@app.get("/api/debug")
def debug(request: Request):
    """Echo what the Mini App actually sent — shows if initData is empty/mangled."""
    init = request.headers.get("x-tg-init") or ""
    return {"has_init": bool(init), "init_len": len(init), "init_head": init[:80],
            "verified_uid": _verify_init_data(init) if init else None}

@app.get("/api/tracks")
def tracks(request: Request):
    uid = _uid(request)
    if not uid: return JSONResponse({"error": "auth"}, 403)
    return {"tracks": user_tracks_full(uid)}

@app.get("/api/build-set")
def build(request: Request, seed_id: int):
    uid = _uid(request)
    if not uid: return JSONResponse({"error": "auth"}, 403)
    chain = build_set(seed_id, uid)
    return {"set": [{"id":t["id"],"title":t["title"],"artist":t.get("artist",""),
                     "bpm":t.get("bpm"),"camelot":t.get("camelot"),"key":t.get("key"),
                     "energy":t.get("energy"),"duration":t.get("duration")} for t in chain]}

@app.get("/api/export")
def export(request: Request, ids: str):
    uid = _uid(request)
    if not uid: return JSONResponse({"error": "auth"}, 403)
    try:
        idlist = [int(x) for x in ids.split(",") if x.strip()]
    except ValueError:
        return JSONResponse({"error": "bad ids"}, 400)
    tracks = tracks_by_ids(idlist, uid)
    m3u, csv = export_tracks(tracks)
    return {"m3u": m3u, "csv": csv, "count": len(tracks)}

@app.get("/api/ai-suggest")
def ai_suggest(request: Request):
    """AI picks a set suggestion from the user's library (simple heuristic + AI summary)."""
    uid = _uid(request)
    if not uid: return JSONResponse({"error": "auth"}, 403)
    tracks = user_tracks_full(uid)
    # fallback: top-energy seed if no AI — the page calls /api/build-set on whatever it returns
    return {"ok": True, "note": "use /api/build-set?seed_id=<id> for the chain"}


# ================= ADMIN (initData → tg id must be superadmin or in subadmins) =================
def _admin(request: Request):
    """→ (uid, is_super) or (None, False). Gate on verified initData only — no uid fallback."""
    init = request.headers.get("x-tg-init") or ""
    uid = _verify_init_data(init)
    if uid is None: return None, False
    return uid, is_superadmin(uid)

def _need_admin(request):
    uid, sup = _admin(request)
    if uid is None or not is_admin(uid):
        return None, JSONResponse({"error": "admin only"}, 403)
    return uid, None

# ---------- dashboard page ----------
@app.get("/admin")
def admin_html():
    return FileResponse(os.path.join(DIR, "admin_app.html"))

@app.get("/api/miniadmin/me")
def admin_me(request: Request):
    uid, sup = _admin(request)
    if uid is None: return JSONResponse({"error": "auth"}, 403)
    return {"uid": uid, "is_admin": is_admin(uid), "is_superadmin": sup}

# ---------- users / subscriptions ----------
@app.get("/api/miniadmin/users")
def adm_users(request: Request):
    uid, err = _need_admin(request)
    if err: return err
    return {"users": all_users()}

@app.get("/api/miniadmin/user/{uid}")
def adm_user(request: Request, uid: int):
    _, err = _need_admin(request)
    if err: return err
    u = user_detail(uid)
    if not u: return JSONResponse({"error": "not found"}, 404)
    u["expires_in_days"] = round((u["expires_at"]-time.time())/86400,1) if u.get("expires_at") else None
    return u

@app.post("/api/miniadmin/user")
async def adm_user_act(request: Request, tg_user_id: int = Form(...), action: str = Form(...),
                       days: int = Form(default=0)):
    _, err = _need_admin(request)
    if err: return err
    if action == "pro":    set_plan(tg_user_id, "pro", days or 30)
    elif action == "free": set_plan(tg_user_id, "free")
    elif action == "extend":
        cur = user_detail(tg_user_id); base = max(cur.get("expires_at") or 0, int(time.time()))
        with _conn() as c: c.execute("UPDATE users SET expires_at=? WHERE tg_user_id=?", (base+(days or 30)*86400, tg_user_id))
    elif action == "ban":
        with _conn() as c: c.execute("UPDATE users SET status='banned' WHERE tg_user_id=?", (tg_user_id,))
    elif action == "unban":
        with _conn() as c: c.execute("UPDATE users SET status='active' WHERE tg_user_id=?", (tg_user_id,))
    else:
        return JSONResponse({"error": "bad action"}, 400)
    return {"ok": True}

# ---------- sub-admins (super-admin only) ----------
@app.get("/api/miniadmin/subadmins")
def adm_sa_list(request: Request):
    uid, sup = _admin(request)
    if not sup: return JSONResponse({"error": "superadmin only"}, 403)
    return {"subadmins": list_subadmins()}

@app.post("/api/miniadmin/subadmins")
async def adm_sa_add(request: Request, tg_user_id: int = Form(...), username: str = Form(default="")):
    uid, sup = _admin(request)
    if not sup: return JSONResponse({"error": "superadmin only"}, 403)
    add_subadmin(tg_user_id, username, uid)
    return {"ok": True}

@app.delete("/api/miniadmin/subadmins/{tid}")
def adm_sa_del(request: Request, tid: int):
    _, sup = _admin(request)
    if not sup: return JSONResponse({"error": "superadmin only"}, 403)
    del_subadmin(tid)
    return {"ok": True}

# ---------- plan limits (defaults) + per-user overrides ----------
@app.get("/api/miniadmin/limits")
def adm_limits(request: Request):
    _, err = _need_admin(request)
    if err: return err
    return {"limits": all_limits()}

@app.post("/api/miniadmin/limits")
async def adm_limits_set(request: Request, plan: str = Form(...), kind: str = Form(...), value: int = Form(...)):
    _, err = _need_admin(request)
    if err: return err
    if plan not in ("free","pro") or kind not in ("dl","ai"): return JSONResponse({"error":"bad args"}, 400)
    set_setting(f"limit_{plan}_{kind}", int(value))
    return {"ok": True}

@app.post("/api/miniadmin/user/limits")
async def adm_user_limits(request: Request, tg_user_id: int = Form(...),
                          dl_limit: str = Form(default=""), ai_limit: str = Form(default="")):
    """Per-user override; empty string = inherit plan default."""
    _, err = _need_admin(request)
    if err: return err
    dl = int(dl_limit) if dl_limit.strip().lstrip("-").isdigit() else None
    ai = int(ai_limit) if ai_limit.strip().lstrip("-").isdigit() else None
    set_user_limits(tg_user_id, dl, ai)
    return {"ok": True}

# ---------- broadcast ----------
@app.post("/api/miniadmin/broadcast")
async def adm_broadcast(request: Request, body: str = Form(default=""),
                        target: str = Form(default="active"), file: UploadFile = None):
    _, err = _need_admin(request)
    if err: return err
    photo = None
    if file:
        photo = os.path.join(UP, f"bc_{int(time.time())}_{file.filename}")
        with open(photo, "wb") as w: w.write(await file.read())
    ok, fail = await _broadcast_all(body, photo, target)
    with _conn() as c:
        c.execute("INSERT INTO broadcasts(body,photo_path,sent_ok,sent_fail,created_at) VALUES(?,?,?,?,?)",
                  (body, photo, ok, fail, int(time.time())))
    return {"ok": True, "sent": ok, "failed": fail}

@app.get("/api/miniadmin/broadcasts")
def adm_bcast_list(request: Request):
    _, err = _need_admin(request)
    if err: return err
    with _conn() as c:
        rows = [dict(r) for r in c.execute("SELECT id,substr(body,1,80) body,photo_path IS NOT NULL has_photo,sent_ok,sent_fail,created_at FROM broadcasts ORDER BY id DESC LIMIT 20").fetchall()]
    return {"broadcasts": rows}

async def _broadcast_all(body, photo, target="active"):
    """Send a message/photo to all users matching target. Returns (ok, fail)."""
    q = "SELECT tg_user_id FROM users WHERE status='active'"
    if target == "pro": q += " AND plan='pro'"
    elif target == "free": q += " AND plan='free'"
    with _conn() as c:
        ids = [r[0] for r in c.execute(q).fetchall()]
    ok = fail = 0
    async with httpx.AsyncClient(timeout=15) as cli:
        for uid_ in ids:
            try:
                if photo:
                    with open(photo, "rb") as ph:
                        r = await cli.post(f"https://api.telegram.org/bot{TOKEN}/sendPhoto",
                                           data={"chat_id": uid_, "caption": body[:1000], "parse_mode": "HTML"},
                                           files={"photo": ph})
                else:
                    r = await cli.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                                       json={"chat_id": uid_, "text": body, "parse_mode": "HTML"})
                ok += 1 if r.json().get("ok") else 0
                fail += 0 if r.json().get("ok") else 1
            except Exception:
                fail += 1
            await asyncio.sleep(0.04)  # ~25 msg/s — under Telegram's 30/s flood limit
    return ok, fail

# ---------- cron jobs (scheduled broadcasts) ----------
SCHEDULES = {"hourly": 3600, "every_6h": 21600, "every_12h": 43200, "daily": 86400}

@app.get("/api/miniadmin/cronjobs")
def adm_cron_list(request: Request):
    _, err = _need_admin(request)
    if err: return err
    return {"cronjobs": cronjob_list()}

@app.post("/api/miniadmin/cronjobs")
async def adm_cron_add(request: Request, name: str = Form(...), body: str = Form(...),
                       schedule: str = Form(...), target: str = Form(default="active"),
                       file: UploadFile = None):
    uid, err = _need_admin(request)
    if err: return err
    if schedule not in SCHEDULES:
        return JSONResponse({"error": "schedule must be hourly|every_6h|every_12h|daily"}, 400)
    photo = None
    if file:
        photo = os.path.join(UP, f"cron_{int(time.time())}_{file.filename}")
        with open(photo, "wb") as w: w.write(await file.read())
    jid = cronjob_add(name, body, photo, schedule, SCHEDULES[schedule], uid)
    return {"ok": True, "id": jid}

@app.post("/api/miniadmin/cronjobs/{jid}/toggle")
def adm_cron_toggle(request: Request, jid: int, enabled: int = Form(...)):
    _, err = _need_admin(request)
    if err: return err
    cronjob_update(jid, enabled=1 if enabled else 0)
    return {"ok": True}

@app.delete("/api/miniadmin/cronjobs/{jid}")
def adm_cron_del(request: Request, jid: int):
    _, err = _need_admin(request)
    if err: return err
    cronjob_del(jid)
    return {"ok": True}

# ---------- cron dispatcher (background thread inside the miniapp service) ----------
def _cron_loop():
    """Every 60s: fire enabled jobs whose interval elapsed. Runs for the life of the service."""
    while True:
        try:
            for job in cronjob_due():
                # mark run BEFORE sending so a crash doesn't double-send
                cronjob_update(job["id"], last_run=int(time.time()))
                try:
                    ok, fail = asyncio.run(_broadcast_all(job["body"], job.get("photo_path"), job.get("target") or "active"))
                    cronjob_update(job["id"], sent_ok=ok, sent_fail=fail)
                except Exception:
                    pass
        except Exception:
            pass
        time.sleep(60)

@app.on_event("startup")
def _start_cron():
    t = threading.Thread(target=_cron_loop, daemon=True)
    t.start()
