import os, re, random, json, base64, urllib.request, urllib.parse
import yt_dlp

PROXY_LIST = [p for p in os.getenv("PROXY_LIST", "").split(",") if p.strip()]
MIX_SITES = ("171mix.com", "172mix.com", "baidudj.com", "baidu.dj")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

def _pick_proxy(url):
    if PROXY_LIST and ("youtube.com" in url or "youtu.be" in url or "spotify.com" in url):
        return random.choice(PROXY_LIST)
    return None

def _is_mix(url):
    return any(s in url for s in MIX_SITES)

# ---------- Spotify ----------
_sp_token = None
_sp_token_exp = 0

def _sp_creds():
    return os.getenv("SPOTIFY_CLIENT_ID",""), os.getenv("SPOTIFY_CLIENT_SECRET","")

def _sp_token_get():
    global _sp_token, _sp_token_exp
    import time
    if _sp_token and time.time() < _sp_token_exp - 60:
        return _sp_token
    cid, cs = _sp_creds()
    if not cid: return None
    req = urllib.request.Request(
        "https://accounts.spotify.com/api/token",
        data=b"grant_type=client_credentials",
        headers={"Authorization": "Basic " + base64.b64encode(f"{cid}:{cs}".encode()).decode()})
    j = json.loads(urllib.request.urlopen(req, timeout=15).read())
    _sp_token = j["access_token"]; _sp_token_exp = time.time() + j["expires_in"]
    return _sp_token

def _spotify_track(url):
    """Get {title, artist, album, duration, isrc} from a Spotify track/album/playlist URL."""
    m = re.search(r"spotify\.com/(?:intl-[^/]+/)?(track|album|playlist)/([A-Za-z0-9]+)", url)
    if not m: return None
    kind, oid = m.group(1), m.group(2)
    tok = _sp_token_get()
    if not tok: return None
    def api(p):
        req = urllib.request.Request("https://api.spotify.com/v1/"+p, headers={"Authorization": f"Bearer {tok}"})
        return json.loads(urllib.request.urlopen(req, timeout=15).read())
    if kind == "track":
        t = api(f"tracks/{oid}")
        return {"title": t["name"], "artist": t["artists"][0]["name"],
                "album": t["album"]["name"], "duration_ms": t["duration_ms"],
                "isrc": t.get("external_ids",{}).get("isrc")}
    return None  # playlists/albums: bot reports track count, handles later

def _yt_search(query):
    """Search YouTube, return first video id."""
    opts = {"quiet": True, "no_warnings": True, "default_search": "ytsearch1", "noplaylist": True}
    _ck = os.path.join(os.path.dirname(__file__), "cookies.txt")
    if os.path.exists(_ck):
        opts["cookiefile"] = _ck
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch1:{query}", download=False)
        e = info["entries"][0] if info and info.get("entries") else None
        return "https://youtu.be/" + e["id"] if e else None

def extract(url, outdir, progress_cb=None):
    os.makedirs(outdir, exist_ok=True)
    proxy = _pick_proxy(url)

    if _is_mix(url):
        return scrape_mix(url, outdir)

    # Spotify: metadata → YouTube search → download
    if "spotify.com" in url:
        sp = _spotify_track(url)
        if sp:
            query = f"{sp['title']} {sp['artist']} audio"
            yt = _yt_search(query)
            if yt:
                d = _download(yt, outdir)
                d["title"] = sp["title"]; d["artist"] = sp["artist"]
                d["album"] = sp.get("album",""); d["site"] = "spotify→youtube"
                d["duration"] = sp["duration_ms"]//1000 if sp.get("duration_ms") else d.get("duration")
                return d
        raise RuntimeError("Spotify link found but couldn't resolve it — check SPOTIFY_CLIENT_ID/SECRET in .env or that the link is a track (not album/playlist yet)")

    return _download(url, outdir, progress_cb)

def _download(url, outdir, progress_cb=None):
    opts = {
        "format": "bestaudio/best",
        "outtmpl": os.path.join(outdir, "%(title).80s.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": ([lambda d: progress_cb(d.get("downloaded_bytes", 0), d.get("total_bytes") or 0)] if progress_cb else []),
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "320"}],
        "writethumbnail": False,
        # writable cache/cookie jar for sites that set challenge cookies (TikTok etc.)
        "cookiefile": os.path.join(outdir, "_cookies.txt"),
        "cachedir": outdir,
    }
    proxy = _pick_proxy(url)
    if proxy: opts["proxy"] = proxy
    _ck = os.path.join(os.path.dirname(__file__), "cookies.txt")
    if os.path.exists(_ck) and ("youtube.com" in url or "youtu.be" in url):
        opts["cookiefile"] = _ck
        # keep outdir-writable cachedir even when the jar points at the shared cookies file
        opts["cachedir"] = outdir

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if info:
                fp = os.path.splitext(ydl.prepare_filename(info))[0] + ".mp3"
                if os.path.exists(fp):
                    return {"filepath": fp, "title": info.get("title", "unknown"),
                            "artist": info.get("uploader", "") or info.get("channel", ""),
                            "duration": info.get("duration"), "thumbnail": info.get("thumbnail"),
                            "abr": info.get("abr"),
                            "site": info.get("extractor_key", "")}
    except Exception:
        return scrape_generic(url, outdir)
    raise RuntimeError("yt-dlp produced no file")

def _title_of(html):
    m = re.search(r"<title>([^<]+)</title>", html)
    return m.group(1).strip() if m else ""

import subprocess

def _ensure_mp3(path, outdir):
    """Extract audio (mp4/aac/m4a/etc) → mp3 so librosa can read it."""
    os.makedirs(outdir, exist_ok=True)
    if path.lower().endswith(".mp3"): return path
    out = os.path.join(outdir, os.path.splitext(os.path.basename(path))[0] + ".mp3")
    subprocess.run(["ffmpeg", "-y", "-i", path, "-vn", "-codec:a", "libmp3lame", "-b:a", "320k", out],
                   check=True, capture_output=True)
    return out

def loudnorm_to(path, outdir, target_lufs=-16.0, window_db=4.0):
    """Measure input LUFS; only re-encode if the track is >window_db off target.
    Returns the mp3 to send (normalized copy or the original when already close)."""
    import json
    mp3 = _ensure_mp3(path, outdir)
    # Pass 1: measure
    r = subprocess.run(
        ["ffmpeg","-y","-i",mp3,"-af","loudnorm=I=-24:TP=-1.5:LRA=11:print_format=json","-f","null","-"],
        capture_output=True, text=True)
    meas = {}
    try:
        j = json.loads(r.stderr[r.stderr.rindex("{"):r.stderr.rindex("}")+1])
        meas = {k: float(j[k]) for k in ("input_i","input_tp","input_lra","input_thresh")}
    except Exception:
        pass
    # Skip normalization when the source is already within ±window_db of target
    if meas and abs(meas["input_i"] - target_lufs) <= window_db:
        return mp3
    # Pass 2: normalize to target.
    # - Boosting (input quieter): linear=true + measured_* (clean gain, no limiter)
    # - Attenuating (input louder): single-pass linear=false, NO measured_* (ffmpeg rejects
    #   linear=false when measured_* params are passed — it only allows them with linear=true)
    out = os.path.join(outdir, os.path.splitext(os.path.basename(mp3))[0] + "_norm.mp3")
    af = f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11"
    if meas and meas["input_i"] < target_lufs:
        af += (f":measured_I={meas['input_i']}:measured_TP={meas['input_tp']}"
               f":measured_LRA={meas['input_lra']}:measured_thresh={meas['input_thresh']}:linear=true")
    else:
        af += ":linear=false"
    # normalize → wav → encode mp3 (avoids ffmpeg's resample-in-filtergraph quirk with linear=false)
    tmp_wav = os.path.join(outdir, "_norm_tmp.wav")
    subprocess.run(["ffmpeg","-y","-i",mp3,"-af",af,tmp_wav], check=True, capture_output=True)
    subprocess.run(["ffmpeg","-y","-i",tmp_wav,"-codec:a","libmp3lame","-b:a","320k",out],
                   check=True, capture_output=True)
    os.remove(tmp_wav)
    return out

def scrape_mix(url, outdir):
    """172mix/171mix/baidudj/baidu.dj: pull a direct audio URL from the page HTML."""
    req = urllib.request.Request(url, headers=UA)
    html = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", errors="ignore")
    host = urllib.parse.urlparse(url).netloc
    stem = host.split(".")[-2]  # '172mix' / 'baidu'

    # baidu.dj: playurl var + djserver = aliyun OSS bucket
    if "baidu.dj" in host:
        m = re.search(r'playurl\s*=\s*["\']([^"\']+)["\']', html)
        if not m: raise RuntimeError("baidu.dj: no playurl found")
        target = "https://baidudj.oss-cn-hangzhou.aliyuncs.com/mp4" + m.group(1)
    else:
        cands = re.findall(r'https?://[^"\'\s<>]+\.(?:mp3|m4a|wav|flac)[^"\'\s<>]*', html)
        cdn = [c for c in cands if "mp3." in c or stem in c]
        target = (cdn or cands)[0] if (cdn or cands) else None
        if not target:
            raise RuntimeError("No direct audio URL found on mix page — layout may have changed")
    fn = os.path.join(outdir, _safe(target))
    # mix-site CDN needs Referer + UA or it 403s
    req = urllib.request.Request(target, headers={**UA, "Referer": url})
    with urllib.request.urlopen(req, timeout=60) as r, open(fn, "wb") as w:
        w.write(r.read())
    fn = _ensure_mp3(fn, outdir)
    title = _title_of(html) or os.path.splitext(os.path.basename(fn))[0]
    return {"filepath": fn, "title": title, "artist": "", "duration": None,
            "thumbnail": None, "abr": 320, "site": host.replace("www.", "")}

def scrape_generic(url, outdir):
    """Fallback: pull the page, grab the first direct media URL."""
    req = urllib.request.Request(url, headers=UA)
    html = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", errors="ignore")
    cands = re.findall(r'https?://[^"\'\s<>]+\.(?:mp3|m4a|ogg|wav|flac)[^"\'\s<>]*', html)
    if not cands:
        raise RuntimeError("No media URL found on page")
    target = cands[0]
    fn = os.path.join(outdir, _safe(target))
    urllib.request.urlretrieve(target, fn)
    return {"filepath": fn, "title": _title_of(html) or os.path.basename(fn), "artist": "",
            "duration": None, "thumbnail": None, "site": "generic"}

def _safe(url):
    name = re.sub(r'[^A-Za-z0-9_\-. ]', '', os.path.basename(urllib.parse.urlparse(url).path))[:80]
    return name or "track.mp3"
