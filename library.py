import sqlite3, os, time, threading
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
DB = os.path.join(os.path.dirname(__file__), "library.db")
_lock = threading.Lock()

def _conn():
    c = sqlite3.connect(DB, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS tracks(
        id INTEGER PRIMARY KEY AUTOINCREMENT, tg_user_id INTEGER, username TEXT,
        title TEXT, artist TEXT, source_url TEXT, site TEXT, filepath TEXT,
        duration INTEGER, bpm REAL, camelot TEXT, key TEXT, energy REAL, lufs REAL,
        added_at INTEGER DEFAULT 0)""")
    c.execute("""CREATE TABLE IF NOT EXISTS chats(
        id INTEGER PRIMARY KEY AUTOINCREMENT, tg_user_id INTEGER, role TEXT,
        content TEXT, created_at INTEGER DEFAULT 0)""")
    c.execute("""CREATE TABLE IF NOT EXISTS users(
        tg_user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
        plan TEXT DEFAULT 'free', status TEXT DEFAULT 'active',
        expires_at INTEGER DEFAULT 0, joined_at INTEGER DEFAULT 0,
        last_seen INTEGER DEFAULT 0, dl_count INTEGER DEFAULT 0,
        dl_today INTEGER DEFAULT 0, ai_today INTEGER DEFAULT 0,
        usage_date TEXT DEFAULT '',
        dl_limit INTEGER DEFAULT NULL, ai_limit INTEGER DEFAULT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS broadcasts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT, photo_path TEXT,
        sent_ok INTEGER, sent_fail INTEGER, created_at INTEGER DEFAULT 0)""")
    c.execute("""CREATE TABLE IF NOT EXISTS subadmins(
        tg_user_id INTEGER PRIMARY KEY, username TEXT, added_by INTEGER,
        added_at INTEGER DEFAULT 0)""")
    c.execute("""CREATE TABLE IF NOT EXISTS cronjobs(
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, body TEXT,
        photo_path TEXT, schedule TEXT, interval_sec INTEGER,
        target TEXT DEFAULT 'active',
        enabled INTEGER DEFAULT 1, last_run INTEGER DEFAULT 0,
        sent_ok INTEGER DEFAULT 0, sent_fail INTEGER DEFAULT 0,
        created_by INTEGER, created_at INTEGER DEFAULT 0)""")
    c.execute("""CREATE TABLE IF NOT EXISTS settings(
        k TEXT PRIMARY KEY, v TEXT)""")
    # migrate older DBs that lack the new usage/limit columns
    for col, ddl in (("dl_today","INTEGER DEFAULT 0"),("ai_today","INTEGER DEFAULT 0"),
                     ("usage_date","TEXT DEFAULT ''"),("dl_limit","INTEGER DEFAULT NULL"),
                     ("ai_limit","INTEGER DEFAULT NULL")):
        try: c.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
        except sqlite3.OperationalError: pass
    return c

# ---------- users / subscriptions ----------
def touch_user(u):
    with _lock, _conn() as c:
        c.execute("INSERT INTO users(tg_user_id,username,first_name,joined_at,last_seen) "
                  "VALUES(?,?,?,?,?) ON CONFLICT(tg_user_id) DO UPDATE SET "
                  "username=excluded.username, last_seen=excluded.last_seen",
                  (u.id, u.username or "", u.first_name or "", int(time.time()), int(time.time())))

def all_users():
    with _lock, _conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM users ORDER BY last_seen DESC").fetchall()]

def user_row(uid):
    with _lock, _conn() as c:
        r = c.execute("SELECT * FROM users WHERE tg_user_id=?", (uid,)).fetchone()
        return dict(r) if r else None

def set_user(uid, plan=None, status=None, days=None):
    with _lock, _conn() as c:
        if plan is not None:
            c.execute("UPDATE users SET plan=? WHERE tg_user_id=?", (plan, uid))
        if status is not None:
            c.execute("UPDATE users SET status=? WHERE tg_user_id=?", (status, uid))
        if days is not None:
            exp = int(time.time()) + days*86400 if days > 0 else 0
            c.execute("UPDATE users SET expires_at=? WHERE tg_user_id=?", (exp, uid))

def allowed(uid):
    """Gate: banned → False; pro with expired sub → False; else True."""
    u = user_row(uid)
    if not u: return True  # new user — first download creates them
    if u["status"] == "banned": return False
    if u["plan"] == "pro":
        exp = u["expires_at"]
        if exp and exp < time.time(): return False
    return True

def incr_dl(uid):
    with _lock, _conn() as c:
        c.execute("UPDATE users SET dl_count=dl_count+1 WHERE tg_user_id=?", (uid,))

# ---------- tracks ----------
def add_track(tg_user_id, username, d, meta):
    with _lock, _conn() as c:
        c.execute("INSERT INTO tracks(tg_user_id,username,title,artist,source_url,site,filepath,duration,bpm,camelot,key,energy,lufs,added_at) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tg_user_id, username, d["title"], d.get("artist",""), d.get("source_url",""), d.get("site",""),
             d["filepath"], d.get("duration"), meta.get("bpm"), meta.get("camelot"), meta.get("key"),
             meta.get("energy"), meta.get("lufs"), int(time.time())))
        return c.execute("SELECT last_insert_rowid()").fetchone()[0]

def recent_tracks(tg_user_id=None, limit=50):
    q = "SELECT title,artist,bpm,camelot,key,energy FROM tracks"
    args = ()
    if tg_user_id: q += " WHERE tg_user_id=?"; args=(tg_user_id,)
    q += " ORDER BY added_at DESC LIMIT ?"; args += (limit,)
    with _lock, _conn() as c:
        return [dict(r) for r in c.execute(q, args).fetchall()]

# ---------- chat history ----------
def save_chat(tg_user_id, role, content):
    with _lock, _conn() as c:
        c.execute("INSERT INTO chats(tg_user_id,role,content,created_at) VALUES(?,?,?,?)", (tg_user_id, role, content, int(time.time())))

def chat_history(tg_user_id, limit=6):
    with _lock, _conn() as c:
        rows = c.execute("SELECT role,content FROM chats WHERE tg_user_id=? ORDER BY id DESC LIMIT ?", (tg_user_id, limit)).fetchall()
    return [{"role":r,"content":c} for r,c in reversed(rows)]

def user_stats(tg_user_id):
    with _lock, _conn() as c:
        return c.execute("SELECT COUNT(*) FROM tracks WHERE tg_user_id=?", (tg_user_id,)).fetchone()[0]

# ---------- broadcasts ----------
def log_broadcast(body, photo_path, ok, fail):
    with _lock, _conn() as c:
        c.execute("INSERT INTO broadcasts(body,photo_path,sent_ok,sent_fail,created_at) VALUES(?,?,?,?,?)",
                  (body, photo_path, ok, fail, int(time.time())))

def broadcasts(limit=20):
    with _lock, _conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM broadcasts ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]

def active_user_ids():
    with _lock, _conn() as c:
        return [r[0] for r in c.execute("SELECT tg_user_id FROM users WHERE status='active'").fetchall()]

# ---------- sets / export ----------
def user_tracks_full(uid):
    """All the user's tracks with metadata for the set builder."""
    with _lock, _conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT id,title,artist,bpm,camelot,key,energy,duration FROM tracks WHERE tg_user_id=? ORDER BY added_at DESC", (uid,)).fetchall()]

def tracks_by_ids(ids, uid):
    ph = ",".join("?"*len(ids))
    with _lock, _conn() as c:
        return [dict(r) for r in c.execute(
            f"SELECT * FROM tracks WHERE id IN ({ph}) AND tg_user_id=?", (*ids, uid)).fetchall()]

CAMELOT_NUM = {"8B":8,"3B":3,"10B":10,"5B":5,"12B":12,"7B":7,"2B":2,"9B":9,"4B":4,"11B":11,"6B":6,"1B":1,
               "5A":5,"12A":12,"7A":7,"2A":2,"9A":9,"4A":4,"11A":11,"6A":6,"1A":1,"8A":8,"3A":3,"10A":10}

def _camelot_num(c):
    """Convert camelot code → wheel number (1-12) + mode A/B → numeric for ±1 harmonic math."""
    if not c: return None
    m = __import__('re').match(r'(\d+)([AB])', str(c).strip())
    return (int(m.group(1)), m.group(2)) if m else None

def _camelot_str(n, mode):
    return f"{n}{mode}"

def compatible(seed, cand):
    """True if cand is harmonically compatible with seed (same key, ±1 step, or A↔B switch)."""
    sn, sm = _camelot_num(seed.get("camelot"))
    cn, cm = _camelot_num(cand.get("camelot"))
    if sn is None or cn is None: return False
    if sm == cm:
        return abs(sn - cn) <= 1 or abs(sn - cn) == 11  # ±1 on the 12-wheel (wraps)
    # same number, opposite mode = relative major/minor (always compatible)
    return sn == cn

def bpm_ok(a, b, tol=0.06):
    """±6% BPM tolerance — within DJ beatmatching range."""
    if not a or not b: return True  # missing BPM shouldn't block the chain
    return abs(a - b) / max(a, b) <= tol

def build_set(seed_id, uid, limit=20):
    """Chain-compatible tracks from a seed, ordered by rising energy — DJ-usable arc."""
    tracks = user_tracks_full(uid)
    seed = next((t for t in tracks if t["id"] == seed_id), None)
    if not seed: return []
    out = [seed]; used = {seed_id}; cur = seed
    while len(out) < limit:
        cands = [t for t in tracks if t["id"] not in used
                 and compatible(cur, t) and bpm_ok(cur.get("bpm"), t.get("bpm"))]
        if not cands: break
        cur_e = cur.get("energy") or 0
        # Gentle ramp: prefer the lowest-energy candidate still >= current energy
        # (smooth build). If nothing reaches current energy, take the highest
        # available below so the chain keeps going instead of dying early.
        higher = [t for t in cands if (t.get("energy") or 0) >= cur_e]
        nxt = (min(higher, key=lambda t: t.get("energy") or 0) if higher
               else max(cands, key=lambda t: t.get("energy") or 0))
        out.append(nxt); used.add(nxt["id"]); cur = nxt
    return out

def export_tracks(tracks):
    """Build Rekordbox/Serato-ready M3U + CSV text."""
    lines = ["#EXTM3U"]
    rows = ["Title,Artist,BPM,Key,Camelot,Energy,Duration,LUFS,File"]
    for t in tracks:
        dur = int(t.get("duration") or 0)
        lines.append(f"#EXTINF:{dur},{t.get('artist','')} - {t.get('title','')}")
        lines.append(t.get("filepath") or t.get("title",""))
        rows.append(f'"{t.get("title","")}","{t.get("artist","")}",{t.get("bpm") or ""},"{t.get("key") or ""}","{t.get("camelot") or ""}",{t.get("energy") or ""},{dur},{t.get("lufs") or ""},"{os.path.basename(t.get("filepath") or "")}"')
    return "\n".join(lines), "\n".join(rows)

# ---------- sub-admins ----------
def is_admin(uid):
    """Super-admin (env ADMIN_TG_ID) or anyone in the subadmins table."""
    import os
    if str(uid) == os.getenv("ADMIN_TG_ID", ""): return True
    with _lock, _conn() as c:
        return c.execute("SELECT 1 FROM subadmins WHERE tg_user_id=?", (uid,)).fetchone() is not None

def is_superadmin(uid):
    import os
    return str(uid) == os.getenv("ADMIN_TG_ID", "")

def list_subadmins():
    with _lock, _conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM subadmins ORDER BY added_at DESC").fetchall()]

def add_subadmin(tg_user_id, username, added_by):
    with _lock, _conn() as c:
        c.execute("INSERT INTO subadmins(tg_user_id,username,added_by,added_at) VALUES(?,?,?,?) "
                  "ON CONFLICT(tg_user_id) DO UPDATE SET username=excluded.username",
                  (tg_user_id, username or "", added_by, int(time.time())))

def del_subadmin(tg_user_id):
    with _lock, _conn() as c:
        c.execute("DELETE FROM subadmins WHERE tg_user_id=?", (tg_user_id,))

# ---------- cron jobs ----------
def cronjob_list():
    with _lock, _conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM cronjobs ORDER BY id DESC").fetchall()]

def cronjob_add(name, body, photo_path, schedule, interval_sec, created_by):
    with _lock, _conn() as c:
        c.execute("INSERT INTO cronjobs(name,body,photo_path,schedule,interval_sec,created_by,created_at) "
                  "VALUES(?,?,?,?,?,?,?)", (name, body, photo_path, schedule, interval_sec, created_by, int(time.time())))
        return c.execute("SELECT last_insert_rowid()").fetchone()[0]

def cronjob_update(jid, **kw):
    """Partial update: enabled/body/schedule/interval_sec/last_run/sent_ok/sent_fail."""
    if not kw: return
    cols = ",".join(f"{k}=?" for k in kw)
    with _lock, _conn() as c:
        c.execute(f"UPDATE cronjobs SET {cols} WHERE id=?", (*kw.values(), jid))

def cronjob_del(jid):
    with _lock, _conn() as c:
        c.execute("DELETE FROM cronjobs WHERE id=?", (jid,))

def cronjob_due(now=None):
    """Enabled jobs whose last_run + interval <= now."""
    now = now or int(time.time())
    with _lock, _conn() as c:
        rows = c.execute("SELECT * FROM cronjobs WHERE enabled=1").fetchall()
        return [dict(r) for r in rows if (r["last_run"] or 0) + r["interval_sec"] <= now]

# ---------- subscriptions ----------
def set_plan(uid, plan, days=0):
    """plan='pro' → expires_at = now + days*86400 (0 days = far-future). plan='free' → clear."""
    with _lock, _conn() as c:
        if plan == "pro":
            exp = int(time.time()) + days*86400 if days else 32503680000  # year 3000
            c.execute("UPDATE users SET plan='pro',expires_at=? WHERE tg_user_id=?", (exp, uid))
        else:
            c.execute("UPDATE users SET plan='free',expires_at=0 WHERE tg_user_id=?", (uid,))

def user_detail(uid):
    with _lock, _conn() as c:
        u = dict(c.execute("SELECT * FROM users WHERE tg_user_id=?", (uid,)).fetchone() or {})
        u["tracks"] = c.execute("SELECT COUNT(*) FROM tracks WHERE tg_user_id=?", (uid,)).fetchone()[0]
        return u

# ---------- settings (plan defaults, editable in admin dashboard) ----------
DEFAULT_LIMITS = {"free": {"dl": 10, "ai": 5}, "pro": {"dl": 100, "ai": 50}}
def get_setting(k, dflt=None):
    with _lock, _conn() as c:
        r = c.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
        return r[0] if r else dflt
def set_setting(k, v):
    with _lock, _conn() as c:
        c.execute("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))
def plan_limits(plan):
    """{'dl':N,'ai':N} — admin-editable, falls back to DEFAULT_LIMITS."""
    return {"dl": int(get_setting(f"limit_{plan}_dl", DEFAULT_LIMITS.get(plan,{}).get("dl",10))),
            "ai": int(get_setting(f"limit_{plan}_ai", DEFAULT_LIMITS.get(plan,{}).get("ai",5)))}
def all_limits():
    return {p: plan_limits(p) for p in ("free","pro")}

# ---------- daily usage counters + limit enforcement ----------
def _today(): return time.strftime("%Y-%m-%d", time.gmtime())

def _usage(uid):
    """→ (dl_today, ai_today) — resets counters if it's a new UTC day."""
    u = user_detail(uid)
    if not u: return 0, 0
    if u.get("usage_date") != _today():
        with _lock, _conn() as c:
            c.execute("UPDATE users SET dl_today=0,ai_today=0,usage_date=? WHERE tg_user_id=?", (_today(), uid))
        return 0, 0
    return u.get("dl_today") or 0, u.get("ai_today") or 0

def limits_for(uid):
    """Effective limits: user override if set, else plan default. → {'dl':N or None,'ai':N or None}"""
    u = user_detail(uid)
    if not u: return plan_limits("free")
    pl = plan_limits(u.get("plan") or "free")
    return {"dl": u.get("dl_limit") if u.get("dl_limit") is not None else pl["dl"],
            "ai": u.get("ai_limit") if u.get("ai_limit") is not None else pl["ai"]}

def check_limit(uid, kind):
    """kind='dl'|'ai' → (allowed: bool, used:int, limit:int or None)."""
    u = user_detail(uid)
    if not u: return True, 0, None
    used_dl, used_ai = _usage(uid)
    lim = limits_for(uid).get(kind)
    used = used_dl if kind == "dl" else used_ai
    if lim is None: return True, used, None          # unlimited
    return used < lim, used, lim

def bump_usage(uid, kind):
    """Increment today's counter. Call AFTER successful action."""
    _usage(uid)  # ensure reset for new day
    col = "dl_today" if kind == "dl" else "ai_today"
    with _lock, _conn() as c:
        c.execute(f"UPDATE users SET {col}={col}+1 WHERE tg_user_id=?", (uid,))

def set_user_limits(uid, dl=None, ai=None):
    """Per-user override; None = inherit plan default."""
    with _lock, _conn() as c:
        c.execute("UPDATE users SET dl_limit=?,ai_limit=? WHERE tg_user_id=?", (dl, ai, uid))
