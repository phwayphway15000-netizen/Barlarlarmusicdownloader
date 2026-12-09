import os, time, logging
from openai import OpenAI

log = logging.getLogger(__name__)

# --- providers: primary first, then fallbacks (each: name, base_url, api_key_env, model) ---
def _providers():
    provs = [{
        "name": "primary",
        "base_url": os.getenv("AI_BASE_URL", "https://api.openai.com/v1"),
        "api_key": os.getenv("AI_API_KEY", "sk-dummy"),
        "model": os.getenv("AI_MODEL", "gpt-4o-mini"),
    }]
    # Fallback providers from env: AI_FALLBACK_N_BASE_URL / _API_KEY / _MODEL
    for n in ("1", "2", "3"):
        url = os.getenv(f"AI_FALLBACK_{n}_BASE_URL")
        key = os.getenv(f"AI_FALLBACK_{n}_API_KEY")
        mdl = os.getenv(f"AI_FALLBACK_{n}_MODEL")
        if url and key and mdl:
            provs.append({"name": f"fallback{n}", "base_url": url, "api_key": key, "model": mdl})
    return [p for p in provs if p["api_key"] and p["api_key"] != "sk-dummy" or p["name"] == "primary"]

_clients = {}
def _client(p):
    c = _clients.get(p["base_url"])
    if c is None:
        c = OpenAI(base_url=p["base_url"], api_key=p["api_key"], timeout=30)
        _clients[p["base_url"]] = c
    return c

# circuit-breaker: skip a provider for COOLDOWN_S after a hard failure
_down = {}
COOLDOWN_S = 120
def _mark_down(url):
    _down[url] = time.time()
def _is_down(url):
    t = _down.get(url)
    return t is not None and (time.time() - t) < COOLDOWN_S

SYSTEM = """You are Barlalar DJ Assistant, an expert music/DJ knowledge bot for a Telegram music downloader.
You answer questions about DJing: mixing, harmonic mixing (Camelot wheel), BPM matching, energy flow, genres,
equipment, track selection, and you can recommend tracks from the user's library when asked (a list of recent
library tracks is injected as context below when available). Be concise, friendly, casual. If the user sends a
music download link, tell them to just send the link directly (no command needed)."""

def _build_msgs(question, context_tracks, history):
    msgs = [{"role": "system", "content": SYSTEM}]
    if context_tracks:
        lib = "\n".join(f"- {t['title']} — {t.get('artist','')} | {t.get('bpm')} BPM | {t.get('key')} | energy {t.get('energy')}" for t in context_tracks[:50])
        msgs.append({"role": "system", "content": "User's recent library tracks:\n" + lib})
    if history:
        msgs.extend(history[-6:])
    msgs.append({"role": "user", "content": question})
    return msgs

def chat(question, context_tracks=None, history=None):
    """context_tracks: list of dicts {title,artist,bpm,key,energy} from library for RAG grounding.
    Tries primary provider, then each configured fallback, then raises the last error."""
    msgs = _build_msgs(question, context_tracks, history)
    last_err = None
    for p in _providers():
        if _is_down(p["base_url"]):
            log.info("ai provider %s in cooldown, skipping", p["name"])
            continue
        try:
            r = _client(p).chat.completions.create(model=p["model"], messages=msgs, max_tokens=700)
            return r.choices[0].message.content
        except Exception as e:
            last_err = e
            log.warning("ai provider %s failed: %s", p["name"], str(e)[:200])
            _mark_down(p["base_url"])
    raise last_err or RuntimeError("No AI provider configured")
