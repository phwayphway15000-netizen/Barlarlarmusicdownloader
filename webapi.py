import os, sqlite3, subprocess, tempfile, time, httpx
from fastapi import FastAPI, Header, UploadFile, Form
from fastapi.responses import FileResponse, JSONResponse

app = FastAPI()
DIR = os.path.dirname(__file__)
DB = os.path.join(DIR, "library.db")
UP = os.path.join(DIR, "uploads"); os.makedirs(UP, exist_ok=True)
TOKEN = os.getenv("BOT_TOKEN", "")

def _adm(k):
    return bool(k) and k == os.getenv("ADMIN_KEY", "changeme")

def _db():
    c = sqlite3.connect(DB); c.row_factory = sqlite3.Row; return c

@app.get("/")
def index():
    return FileResponse(os.path.join(DIR, "dashboard.html"))

@app.get("/api/health")
def health(): return {"ok": True}

# ---------- stats / overview ----------
@app.get("/api/admin/stats")
def stats(x_admin_key: str = Header(default=""), key: str = ""):
    if not _adm(x_admin_key or key): return JSONResponse({"error":"forbidden"}, 403)
    c = _db()
    t = c.execute("SELECT COUNT(*) n, AVG(bpm) b, AVG(energy) e FROM tracks").fetchone()
    u = c.execute("SELECT COUNT(*) n, SUM(CASE WHEN plan='pro' THEN 1 ELSE 0 END) p, SUM(CASE WHEN status='banned' THEN 1 ELSE 0 END) ban FROM users").fetchone()
    tracks = c.execute("SELECT title,artist,username,tg_user_id,bpm,camelot,key,energy,added_at FROM tracks ORDER BY added_at DESC LIMIT 50").fetchall()
    c.close()
    return {"total_tracks": t["n"], "users": u["n"] or 0, "pro_users": u["p"] or 0, "banned": u["ban"] or 0,
            "avg_bpm": round(t["b"],1) if t["b"] else None, "avg_energy": round(t["e"],1) if t["e"] else None,
            "tracks": [dict(r) for r in tracks]}

# ---------- users / subscriptions ----------
@app.get("/api/admin/users")
def users(x_admin_key: str = Header(default="")):
    if not _adm(x_admin_key): return JSONResponse({"error":"forbidden"}, 403)
    c = _db()
    rows = c.execute("""SELECT u.tg_user_id,u.username,u.first_name,u.plan,u.status,u.expires_at,
                        u.joined_at,u.last_seen,u.dl_count,
                        (SELECT COUNT(*) FROM tracks t WHERE t.tg_user_id=u.tg_user_id) tracks
                        FROM users u ORDER BY last_seen DESC""").fetchall()
    c.close()
    out = []
    for r in rows:
        d = dict(r)
        d["expires_in_days"] = round((r["expires_at"]-time.time())/86400,1) if r["expires_at"] else None
        out.append(d)
    return {"users": out}

@app.post("/api/admin/user")
def user_action(tg_user_id: int = Form(...), action: str = Form(...), days: int = Form(default=0),
                x_admin_key: str = Header(default="")):
    if not _adm(x_admin_key): return JSONResponse({"error":"forbidden"}, 403)
    c = _db()
    if action == "ban":    c.execute("UPDATE users SET status='banned' WHERE tg_user_id=?", (tg_user_id,))
    elif action == "unban": c.execute("UPDATE users SET status='active' WHERE tg_user_id=?", (tg_user_id,))
    elif action == "pro":
        exp = int(time.time()) + (days or 30)*86400
        c.execute("UPDATE users SET plan='pro',expires_at=? WHERE tg_user_id=?", (exp, tg_user_id))
    elif action == "free":  c.execute("UPDATE users SET plan='free',expires_at=0 WHERE tg_user_id=?", (tg_user_id,))
    elif action == "extend":
        cur = c.execute("SELECT expires_at FROM users WHERE tg_user_id=?", (tg_user_id,)).fetchone()
        base = max(cur["expires_at"] or 0, int(time.time()))
        c.execute("UPDATE users SET expires_at=? WHERE tg_user_id=?", (base+(days or 30)*86400, tg_user_id))
    elif action == "delete": c.execute("DELETE FROM users WHERE tg_user_id=?", (tg_user_id,))
    c.commit(); c.close()
    return {"ok": True}

# ---------- youtube cookies ----------
@app.get("/api/admin/cookies")
def cookies_status(x_admin_key: str = Header(default="")):
    if not _adm(x_admin_key): return JSONResponse({"error":"forbidden"}, 403)
    p = os.path.join(DIR, "cookies.txt")
    ok = os.path.exists(p)
    return {"present": ok, "size": os.path.getsize(p) if ok else 0,
            "age_h": round((time.time()-os.path.getmtime(p))/3600,1) if ok else None}

@app.post("/api/admin/cookies")
async def set_cookies(content: str = Form(...), x_admin_key: str = Header(default="")):
    if not _adm(x_admin_key): return JSONResponse({"error":"forbidden"}, 403)
    p = os.path.join(DIR, "cookies.txt")
    with open(p, "w") as f: f.write(content)
    return {"ok": True, "size": len(content)}

@app.delete("/api/admin/cookies")
def del_cookies(x_admin_key: str = Header(default="")):
    if not _adm(x_admin_key): return JSONResponse({"error":"forbidden"}, 403)
    p = os.path.join(DIR, "cookies.txt")
    if os.path.exists(p): os.remove(p)
    return {"ok": True}

# ---------- broadcast ----------
@app.post("/api/admin/broadcast")
async def broadcast(body: str = Form(default=""), file: UploadFile = None,
                    x_admin_key: str = Header(default="")):
    if not _adm(x_admin_key): return JSONResponse({"error":"forbidden"}, 403)
    photo = None
    if file:
        photo = os.path.join(UP, f"bc_{int(time.time())}_{file.filename}")
        with open(photo, "wb") as w: w.write(await file.read())
    c = _db()
    ids = [r[0] for r in c.execute("SELECT tg_user_id FROM users WHERE status='active'").fetchall()]
    ok = fail = 0
    async with httpx.AsyncClient(timeout=15) as cli:
        for uid in ids:
            try:
                if photo:
                    with open(photo,"rb") as ph:
                        r = await cli.post(f"https://api.telegram.org/bot{TOKEN}/sendPhoto",
                                           data={"chat_id": uid, "caption": body[:1000], "parse_mode":"HTML"},
                                           files={"photo": ph})
                else:
                    r = await cli.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                                       json={"chat_id": uid, "text": body, "parse_mode":"HTML"})
                ok += 1 if r.json().get("ok") else 0
                fail += 0 if r.json().get("ok") else 1
            except Exception:
                fail += 1
    c.execute("INSERT INTO broadcasts(body,photo_path,sent_ok,sent_fail,created_at) VALUES(?,?,?,?,?)",
              (body, photo, ok, fail, int(time.time())))
    c.commit(); c.close()
    return {"ok": True, "sent": ok, "failed": fail, "total": len(ids)}

@app.get("/api/admin/broadcasts")
def broadcasts(x_admin_key: str = Header(default="")):
    if not _adm(x_admin_key): return JSONResponse({"error":"forbidden"}, 403)
    c = _db()
    rows = [dict(r) for r in c.execute("SELECT id,substr(body,1,80) body,photo_path IS NOT NULL has_photo,sent_ok,sent_fail,created_at FROM broadcasts ORDER BY id DESC LIMIT 20").fetchall()]
    c.close(); return {"broadcasts": rows}

# ---------- system monitor ----------
@app.get("/api/admin/system")
def system(x_admin_key: str = Header(default="")):
    if not _adm(x_admin_key): return JSONResponse({"error":"forbidden"}, 403)
    def svc(n): return subprocess.run(["systemctl","is-active",n],capture_output=True,text=True).stdout.strip()
    import psutil
    return {
        "cpu_pct": psutil.cpu_percent(interval=1),
        "mem_pct": psutil.virtual_memory().percent,
        "disk_pct": psutil.disk_usage("/").percent,
        "load": [round(x,2) for x in os.getloadavg()],
        "uptime_h": round((time.time()-psutil.boot_time())/3600,1),
        "services": {"barlarlar": svc("barlarlar"), "barlarlar-web": svc("barlarlar-web"), "caddy": svc("caddy")},
        "db_size_mb": round(os.path.getsize(DB)/1e6,2) if os.path.exists(DB) else 0,
    }
