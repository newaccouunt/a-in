import asyncio
import os
import re
import json
import time
import random
import threading
import uuid
import sqlite3
import traceback
from datetime import datetime, timedelta
from collections import deque

from flask import (Flask, jsonify, request, render_template_string,
                   redirect, session, flash)
from telethon import TelegramClient, events, errors
from telethon.sessions import StringSession
from telethon.tl.functions.messages import GetPeerDialogsRequest

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET", "bronx-secret-xyz-2026-change-me-please")
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=7)

_ADMIN_USER = "bronx"
_ADMIN_PASS = "850956"

DB_PATH = "bronx.db"

# ==================== DATABASE ====================
def db_init():
    con = sqlite3.connect(DB_PATH)
    c = con.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS accounts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, api_id TEXT, api_hash TEXT,
        session_string TEXT, bots TEXT, groups TEXT, status TEXT DEFAULT 'pending',
        last_error TEXT, created TEXT,
        flood_until TEXT, flood_count INTEGER DEFAULT 0,
        priority INTEGER DEFAULT 1)""")
    c.execute("""CREATE TABLE IF NOT EXISTS keys(
        id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT UNIQUE, account_id INTEGER,
        expires TEXT, created TEXT, note TEXT, active INTEGER DEFAULT 1,
        usage_count INTEGER DEFAULT 0, max_usage INTEGER DEFAULT 0)""")
    c.execute("""CREATE TABLE IF NOT EXISTS logs(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, level TEXT, message TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS cmd_history(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, account_id INTEGER,
        target TEXT, command TEXT, result TEXT, status TEXT)""")
    # Migrate existing
    try:
        c.execute("ALTER TABLE accounts ADD COLUMN flood_until TEXT")
    except: pass
    try:
        c.execute("ALTER TABLE accounts ADD COLUMN flood_count INTEGER DEFAULT 0")
    except: pass
    try:
        c.execute("ALTER TABLE accounts ADD COLUMN priority INTEGER DEFAULT 1")
    except: pass
    con.commit(); con.close()

db_init()

def db():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    return con

def log_event(level, msg):
    try:
        con = db()
        con.execute("INSERT INTO logs(ts,level,message) VALUES(?,?,?)",
                    (datetime.utcnow().isoformat(), level, msg[:2000]))
        con.commit(); con.close()
    except: pass
    print(f"[{level}] {msg}")

def log_command(account_id, target, command, result, status):
    try:
        con = db()
        con.execute("INSERT INTO cmd_history(ts,account_id,target,command,result,status) VALUES(?,?,?,?,?,?)",
                    (datetime.utcnow().isoformat(), account_id, str(target)[:80],
                     command[:200], str(result)[:1000], status))
        con.commit(); con.close()
    except: pass


# ==================== ACCOUNT CLIENT (with anti-flood) ====================
class AccountClient:
    def __init__(self, account_row):
        self.id = account_row["id"]
        self.name = account_row["name"]
        self.api_id = int(account_row["api_id"])
        self.api_hash = account_row["api_hash"]
        self.session_string = account_row["session_string"]
        self.bots = json.loads(account_row["bots"] or "[]")
        self.groups = json.loads(account_row["groups"] or "[]")
        self.client = None
        self.loop = None
        self.ready = False
        self.status = "pending"
        self.last_error = None
        self.flood_until = 0.0
        self.last_send_time = 0.0
        self.min_gap = 1.5  # seconds between messages (safe)
        self.recent_targets = deque(maxlen=50)
        self._lock = threading.Lock()

    def _update_db(self):
        try:
            con = db()
            con.execute(
                "UPDATE accounts SET status=?, last_error=?, flood_until=? WHERE id=?",
                (self.status, self.last_error,
                 datetime.utcfromtimestamp(self.flood_until).isoformat() if self.flood_until > time.time() else None,
                 self.id))
            con.commit(); con.close()
        except: pass

    def is_flooded(self):
        return time.time() < self.flood_until

    def flood_remaining(self):
        return max(0, int(self.flood_until - time.time()))

    def _set_flood(self, seconds):
        self.flood_until = time.time() + seconds
        try:
            con = db()
            con.execute("UPDATE accounts SET flood_count=flood_count+1, flood_until=? WHERE id=?",
                        (datetime.utcfromtimestamp(self.flood_until).isoformat(), self.id))
            con.commit(); con.close()
        except: pass
        log_event("WARN", f"[ACC {self.id}] FLOOD detected — cooling down {seconds}s")

    def start(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.status = "connecting"
            self._update_db()
            log_event("INFO", f"[ACC {self.id}:{self.name}] connecting...")
            self.client = TelegramClient(
                StringSession(self.session_string), self.api_id, self.api_hash,
                connection_retries=5, retry_delay=2, timeout=30,
                device_model="Desktop", system_version="Windows 10",
                app_version="4.8.1", lang_code="en",
            )
            self.loop.run_until_complete(self.client.connect())
            authorized = self.loop.run_until_complete(self.client.is_user_authorized())
            if not authorized:
                self.status = "session_invalid"
                self.last_error = "Session invalid/expired"
                self._update_db()
                log_event("ERROR", f"[ACC {self.id}] session invalid")
                return
            me = self.loop.run_until_complete(self.client.get_me())
            self.status = "online"
            self.last_error = None
            self.ready = True
            self._update_db()
            log_event("INFO", f"[ACC {self.id}:{self.name}] ONLINE as {me.first_name} ({me.id})")
            self.loop.run_forever()
        except Exception as e:
            self.status = "error"
            self.last_error = f"{type(e).__name__}: {e}"
            self._update_db()
            log_event("ERROR", f"[ACC {self.id}] {self.last_error}")

    def run_coro(self, coro):
        if not self.ready or self.loop is None:
            raise RuntimeError(f"Not ready (status={self.status})")
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def throttle_wait(self):
        """Ensure minimum gap between sends."""
        now = time.time()
        elapsed = now - self.last_send_time
        if elapsed < self.min_gap:
            time.sleep(self.min_gap - elapsed)
        self.last_send_time = time.time()


CLIENTS = {}


def load_all_accounts():
    con = db()
    rows = con.execute("SELECT * FROM accounts").fetchall()
    con.close()
    for row in rows:
        ac = AccountClient(row)
        CLIENTS[ac.id] = ac
        threading.Thread(target=ac.start, daemon=True).start()


def start_account_by_id(aid):
    con = db()
    row = con.execute("SELECT * FROM accounts WHERE id=?", (aid,)).fetchone()
    con.close()
    if not row: return None
    # Kill old
    old = CLIENTS.get(aid)
    if old and old.client and old.loop:
        try:
            asyncio.run_coroutine_threadsafe(old.client.disconnect(), old.loop)
        except: pass
    ac = AccountClient(row)
    CLIENTS[ac.id] = ac
    threading.Thread(target=ac.start, daemon=True).start()
    return ac


# ==================== SEND LOGIC (robust, anti-flood) ====================
async def _resolve_entity(ac, target):
    """Resolve target entity safely to avoid PeerFlood from unknown peers."""
    try:
        if isinstance(target, int) or (isinstance(target, str) and target.lstrip('-').isdigit()):
            try:
                return await ac.client.get_entity(int(target))
            except Exception:
                pass
        return await ac.client.get_entity(target)
    except Exception as e:
        # Try warming: dialogs fetch
        try:
            await ac.client.get_dialogs(limit=100)
            if isinstance(target, int) or (isinstance(target, str) and str(target).lstrip('-').isdigit()):
                return await ac.client.get_entity(int(target))
            return await ac.client.get_entity(target)
        except Exception as e2:
            raise RuntimeError(f"cannot resolve {target}: {e2}")


async def _send_with_retry(ac, target, command, wait_sec=40, max_retries=3):
    """Send command with PeerFlood retry & entity resolution."""
    attempt = 0
    last_err = None
    while attempt < max_retries:
        attempt += 1
        try:
            if not ac.client.is_connected():
                await ac.client.connect()

            # Resolve entity first (prevents most PeerFlood)
            try:
                entity = await _resolve_entity(ac, target)
            except Exception as re_:
                return f"ERROR::resolve_failed: {re_}"

            # Send
            sent = await ac.client.send_message(entity, command)
            log_event("INFO", f"[ACC {ac.id}] sent '{command[:40]}' to {target}")

            result_text = None
            start = time.time()

            @ac.client.on(events.NewMessage(chats=entity))
            async def handler(event):
                nonlocal result_text
                if result_text: return
                if event.message.out: return
                if event.message.id <= sent.id: return
                t = event.message.text or ""
                skip = ["Processing", "Fetching", "⏳", "Please wait",
                        "Searching", "ᴡᴀɪᴛ", "Loading"]
                if any(k in t for k in skip): return
                if ("{" in t and "}" in t) or ("[" in t and "]" in t):
                    result_text = t
                elif any(k in t for k in ["SUCCESS", "Details", "Response:"]):
                    result_text = t

            while time.time() - start < wait_sec:
                if result_text: break
                await asyncio.sleep(0.7)

            try:
                ac.client.remove_event_handler(handler)
            except: pass

            if result_text:
                return result_text.replace("Response:", "").strip()
            return None  # timeout

        except errors.FloodWaitError as e:
            wait = int(e.seconds) + 5
            ac._set_flood(wait)
            log_event("WARN", f"[ACC {ac.id}] FloodWait {e.seconds}s on attempt {attempt}")
            last_err = f"FloodWait {e.seconds}s"
            if attempt >= max_retries:
                return f"ERROR::FloodWait {e.seconds}s — account cooling down"
            await asyncio.sleep(min(wait, 30))

        except errors.PeerFloodError as e:
            wait = 60 + attempt * 30
            ac._set_flood(wait)
            log_event("WARN", f"[ACC {ac.id}] PeerFlood attempt {attempt} — cooling {wait}s")
            last_err = "PeerFloodError"
            if attempt >= max_retries:
                return "ERROR::PeerFloodError — account rate-limited, try again in ~1 hour or add another account"
            await asyncio.sleep(min(wait, 60))

        except (errors.UserIsBlockedError, errors.ChatWriteForbiddenError) as e:
            return f"ERROR::{type(e).__name__}: bot blocked or no write access"

        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            log_event("ERROR", f"[ACC {ac.id}] attempt {attempt}: {last_err}")
            if attempt >= max_retries:
                return f"ERROR::{last_err}"
            await asyncio.sleep(2 * attempt)

    return f"ERROR::{last_err or 'unknown'}"


def send_command(ac, target, command):
    """Thread-safe send wrapper."""
    if ac.is_flooded():
        return f"ERROR::Account flooded, retry in {ac.flood_remaining()}s"
    with ac._lock:
        ac.throttle_wait()
        try:
            fut = ac.run_coro(_send_with_retry(ac, target, command))
            return fut.result(timeout=90)
        except Exception as e:
            return f"ERROR::{type(e).__name__}: {e}"


def clean_result(raw):
    if not raw: return raw
    raw = raw.strip()
    start = None
    for i, ch in enumerate(raw):
        if ch in "{[": start = i; break
    if start is None: return raw
    end = max(raw.rfind("}"), raw.rfind("]"))
    if end < start: return raw
    js = raw[start:end+1]
    try: data = json.loads(js)
    except: return js

    def strip(d):
        if isinstance(d, dict):
            d.pop("api_by", None)
            return {k: strip(v) for k, v in d.items()}
        if isinstance(d, list): return [strip(x) for x in d]
        return d
    return strip(data)


def check_key(key):
    con = db()
    row = con.execute("SELECT * FROM keys WHERE key=? AND active=1", (key,)).fetchone()
    if not row:
        con.close(); return None
    try:
        exp = datetime.fromisoformat(row["expires"])
        if datetime.utcnow() > exp:
            con.close(); return None
    except:
        con.close(); return None
    if row["max_usage"] and row["usage_count"] >= row["max_usage"]:
        con.close(); return None
    con.execute("UPDATE keys SET usage_count=usage_count+1 WHERE key=?", (key,))
    con.commit()
    row = con.execute("SELECT * FROM keys WHERE key=?", (key,)).fetchone()
    con.close()
    return row


# ==================== TARGET RESOLUTION ====================
def pick_targets(ac, target_alias):
    """Returns ordered list of candidate targets (primary + fallbacks)."""
    targets = []
    if target_alias.startswith('group'):
        idx = 0
        m = re.match(r'group(\d*)', target_alias)
        if m and m.group(1): idx = int(m.group(1)) - 1
        if ac.groups:
            primary = ac.groups[idx] if 0 <= idx < len(ac.groups) else ac.groups[0]
            try: primary = int(primary)
            except: pass
            targets.append(primary)
            # fallback: all other groups
            for g in ac.groups:
                if g == primary: continue
                try: g2 = int(g)
                except: g2 = g
                targets.append(g2)
            # then bots
            for b in ac.bots: targets.append(b)
    elif target_alias.startswith('bot'):
        idx = 0
        m = re.match(r'bot(\d*)', target_alias)
        if m and m.group(1): idx = int(m.group(1)) - 1
        if ac.bots:
            primary = ac.bots[idx] if 0 <= idx < len(ac.bots) else ac.bots[0]
            targets.append(primary)
            for b in ac.bots:
                if b == primary: continue
                targets.append(b)
            for g in ac.groups:
                try: g2 = int(g)
                except: g2 = g
                targets.append(g2)
    else:
        if ac.groups:
            try: targets.append(int(ac.groups[0]))
            except: targets.append(ac.groups[0])
        targets.extend(ac.bots)
        for g in ac.groups[1:]:
            try: targets.append(int(g))
            except: targets.append(g)
    # dedupe preserving order
    seen = set()
    out = []
    for t in targets:
        if t in seen: continue
        seen.add(t); out.append(t)
    return out


# ==================== CORE: process command ====================
def process_command(key, target_alias, command, value):
    row = check_key(key)
    if not row:
        return {"error": "Invalid or expired key"}, 401

    ac = CLIENTS.get(row['account_id'])
    if not ac:
        return {"error": "Account not found"}, 503
    if not ac.ready:
        return {"error": f"Account not ready: {ac.last_error or ac.status}"}, 503
    if ac.is_flooded():
        return {
            "error": f"Account rate-limited (PeerFlood). Retry in {ac.flood_remaining()}s",
            "retry_after": ac.flood_remaining(),
            "status": "flooded"
        }, 429

    targets = pick_targets(ac, target_alias)
    if not targets:
        return {"error": "No target configured for this account"}, 400

    full_command = f"/{command} {value}"
    last_err = None
    tried = []

    for tgt in targets[:4]:  # try up to 4 fallbacks
        tried.append(str(tgt))
        raw = send_command(ac, tgt, full_command)
        if raw is None:
            last_err = f"Timeout on {tgt}"
            log_command(ac.id, tgt, full_command, "TIMEOUT", "timeout")
            continue
        if raw.startswith("ERROR::"):
            last_err = raw[7:]
            log_command(ac.id, tgt, full_command, last_err, "error")
            # PeerFlood → don't try other targets, account is globally limited
            if "PeerFlood" in last_err or "FloodWait" in last_err:
                return {
                    "error": last_err,
                    "retry_after": ac.flood_remaining(),
                    "status": "flooded"
                }, 429
            continue
        # Success
        cleaned = clean_result(raw)
        log_command(ac.id, tgt, full_command, str(cleaned)[:500], "success")
        return {
            "command": full_command,
            "target": str(tgt),
            "tried": tried,
            "status": "success",
            "data": cleaned
        }, 200

    return {"error": last_err or "All targets failed", "tried": tried}, 502


# ==================== ROUTES ====================
HOMEPAGE = """
<!DOCTYPE html><html><head><meta charset="utf-8"><title>OSINT API</title>
<style>
body{background:linear-gradient(135deg,#0f172a,#1e1b4b);color:#e2e8f0;font-family:sans-serif;padding:40px;text-align:center;min-height:100vh;margin:0}
h1{background:linear-gradient(90deg,#38bdf8,#c084fc);-webkit-background-clip:text;-webkit-text-fill-color:transparent;font-size:2.8rem}
.card{background:#1e293b;padding:30px;border-radius:12px;max-width:700px;margin:20px auto;border:1px solid #334155}
code{background:#0f172a;padding:6px 12px;border-radius:5px;color:#6ee7b7;display:block;margin:8px 0;font-size:.9rem;word-break:break-all}
h3{color:#38bdf8;margin-top:20px}
</style></head><body>
<h1>🔍 OSINT API</h1>
<div class="card">
<h3>Slash format (recommended)</h3>
<code>/key/BRX-YOURKEY/bot/num/6291228732</code>
<code>/key/BRX-YOURKEY/group/num/6291228732</code>
<code>/key/BRX-YOURKEY/bot1/rc/WB26AW3880</code>
<h3>Legacy format</h3>
<code>/key=BRX-YOURKEY~bot?num=6291228732</code>
</div>
<p style="color:#64748b;margin-top:40px">Panel: <a href="/bronx-web-panel" style="color:#38bdf8">/bronx-web-panel</a></p>
</body></html>
"""

ADMIN_LOGIN = """
<!DOCTYPE html><html><head><meta charset="utf-8"><title>Login</title>
<style>
*{box-sizing:border-box}
body{background:radial-gradient(circle at 20% 20%,#1e1b4b,#0f172a);color:#e2e8f0;font-family:system-ui,sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:20px}
.box{background:rgba(30,41,59,.95);padding:50px 40px;border-radius:16px;width:100%;max-width:380px;border:1px solid #334155;box-shadow:0 20px 60px rgba(0,0,0,.5)}
h2{margin:0 0 8px;color:#38bdf8;text-align:center}
input{width:100%;padding:14px;margin:8px 0;background:#0f172a;color:#fff;border:1px solid #334155;border-radius:8px}
button{width:100%;padding:14px;background:linear-gradient(90deg,#38bdf8,#818cf8);color:#0f172a;border:none;border-radius:8px;font-weight:bold;cursor:pointer;margin-top:15px}
.err{color:#f87171;margin-top:15px;font-size:.85rem;text-align:center;background:#450a0a;padding:10px;border-radius:6px}
</style></head><body><div class="box">
<h2>🔐 Admin Panel</h2>
<form method="POST">
<input name="u" placeholder="Username" required autofocus>
<input name="p" type="password" placeholder="Password" required>
<button>Sign In</button></form>
{% if err %}<div class="err">{{err}}</div>{% endif %}
</div></body></html>
"""

ADMIN_DASH = """
<!DOCTYPE html><html><head><meta charset="utf-8"><title>Admin Panel</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#0a0e1a;color:#e2e8f0;font-family:system-ui,sans-serif}
.header{background:linear-gradient(90deg,#1e293b,#312e81);padding:15px 30px;display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid #334155;position:sticky;top:0;z-index:100}
.header h1{font-size:1.3rem;background:linear-gradient(90deg,#38bdf8,#c084fc);-webkit-background-clip:text;-webkit-text-fill-color:transparent}
.header .nav a{color:#38bdf8;text-decoration:none;margin-left:20px;font-size:.9rem}
.header .nav a.logout{color:#f87171}
.container{max-width:1300px;margin:0 auto;padding:25px}
h2{color:#38bdf8;font-size:1.15rem;margin:30px 0 12px;padding-left:10px;border-left:3px solid #38bdf8}
.card{background:rgba(30,41,59,.6);border:1px solid #334155;border-radius:12px;padding:20px;margin-bottom:15px}
input,textarea,select{width:100%;padding:11px;margin:5px 0;background:#0f172a;color:#fff;border:1px solid #334155;border-radius:7px;font-family:inherit}
textarea{font-family:monospace;resize:vertical}
button{padding:10px 22px;background:linear-gradient(90deg,#38bdf8,#818cf8);color:#0f172a;border:none;border-radius:7px;font-weight:600;cursor:pointer}
button.danger{background:#ef4444;color:#fff}
button.small{padding:6px 12px;font-size:.8rem}
button.success{background:linear-gradient(90deg,#10b981,#34d399)}
table{width:100%;border-collapse:collapse;margin-top:10px}
th,td{padding:10px;text-align:left;border-bottom:1px solid #334155;font-size:.85rem;vertical-align:top}
th{color:#38bdf8;font-size:.75rem;text-transform:uppercase}
tr:hover{background:rgba(56,189,248,.04)}
.badge{display:inline-block;padding:3px 10px;border-radius:12px;font-size:.72rem;font-weight:600}
.badge.online{background:#064e3b;color:#6ee7b7}
.badge.offline{background:#450a0a;color:#f87171}
.badge.connecting{background:#422006;color:#fbbf24}
.badge.pending{background:#1e293b;color:#94a3b8}
.badge.error{background:#450a0a;color:#f87171}
.badge.flooded{background:#78350f;color:#fde68a}
code{background:#0f172a;padding:4px 8px;border-radius:5px;font-family:monospace;font-size:.82rem;color:#6ee7b7}
pre{background:#0f172a;padding:12px;border-radius:7px;overflow-x:auto;font-size:.8rem;color:#6ee7b7;border:1px solid #334155;white-space:pre-wrap;word-break:break-all}
.row{display:flex;gap:10px}.row>*{flex:1}
.flash{background:#064e3b;color:#6ee7b7;padding:12px 18px;border-radius:8px;margin-bottom:15px;border:1px solid #10b981}
.flash.err{background:#450a0a;color:#f87171;border-color:#ef4444}
.stat-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}
.stat{background:linear-gradient(135deg,#1e293b,#1e1b4b);border:1px solid #334155;border-radius:10px;padding:18px;text-align:center}
.stat .num{font-size:2rem;font-weight:700;background:linear-gradient(90deg,#38bdf8,#c084fc);-webkit-background-clip:text;-webkit-text-fill-color:transparent}
.stat .lbl{color:#94a3b8;font-size:.8rem;margin-top:4px}
details{margin-top:8px}summary{cursor:pointer;color:#94a3b8;font-size:.85rem}
.copy{cursor:pointer;color:#38bdf8;font-size:.75rem}
.err{color:#f87171;font-size:.78rem}
.green{color:#6ee7b7}.yellow{color:#fbbf24}.red{color:#f87171}
</style>
<script>
function copyText(t){navigator.clipboard.writeText(t);alert('Copied: '+t)}
function testCmd(aid){
  const cmd=prompt('Enter command (e.g. num 6291228732 or /num 6291228732):');
  if(!cmd)return;
  const target=prompt('Target (bot/group/bot1/group1):','bot');
  if(!target)return;
  fetch('/bronx-web-panel/test_cmd/'+aid+'?target='+encodeURIComponent(target)+'&cmd='+encodeURIComponent(cmd))
    .then(r=>r.json()).then(d=>alert(JSON.stringify(d,null,2)));
}
</script>
</head><body>
<div class="header">
<h1>🔍 Bronx Admin</h1>
<div class="nav">
<a href="/bronx-web-panel/dash">Dashboard</a>
<a href="/bronx-web-panel/logs">Logs</a>
<a href="/bronx-web-panel/history">History</a>
<a href="/health" target="_blank">Health</a>
<a href="/bronx-web-panel/logout" class="logout">Logout</a>
</div></div>
<div class="container">
{% with msgs = get_flashed_messages(with_categories=true) %}
{% for cat,msg in msgs %}<div class="flash {{cat}}">{{msg}}</div>{% endfor %}
{% endwith %}

<div class="stat-grid">
<div class="stat"><div class="num">{{stats.total_accounts}}</div><div class="lbl">Accounts</div></div>
<div class="stat"><div class="num">{{stats.online}}</div><div class="lbl">Online</div></div>
<div class="stat"><div class="num">{{stats.flooded}}</div><div class="lbl">Flooded</div></div>
<div class="stat"><div class="num">{{stats.total_keys}}</div><div class="lbl">Total Keys</div></div>
<div class="stat"><div class="num">{{stats.active_keys}}</div><div class="lbl">Active Keys</div></div>
</div>

<h2>➕ Add Account</h2>
<div class="card"><form method="POST" action="/bronx-web-panel/add_account">
<input name="name" placeholder="Account name" required>
<div class="row">
<input name="api_id" placeholder="API_ID" required>
<input name="api_hash" placeholder="API_HASH" required>
</div>
<textarea name="session_string" placeholder="SESSION_STRING" rows="3" required></textarea>
<textarea name="bots" placeholder="Bots: @SSOSINTBOT,@OtherBot" rows="2"></textarea>
<textarea name="groups" placeholder="Groups: -1004331274960,-100xxx" rows="2"></textarea>
<button>Add Account</button></form></div>

<h2>👥 Accounts ({{accounts|length}})</h2>
{% for a in accounts %}
<div class="card">
<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
<div><b>#{{a.id}} — {{a.name}}</b>
{% if a.flood_active %}<span class="badge flooded">🌊 flood {{a.flood_remaining}}s</span>
{% else %}<span class="badge {{a.status}}">{{a.status}}</span>{% endif %}
{% if a.flood_count %}<small style="color:#f87171"> flood×{{a.flood_count}}</small>{% endif %}
</div>
<div style="display:flex;gap:6px;flex-wrap:wrap">
<button class="small success" onclick="testCmd({{a.id}})">🧪 Test</button>
<form method="POST" action="/bronx-web-panel/restart_account/{{a.id}}" style="display:inline">
<button class="small">🔄</button></form>
<form method="POST" action="/bronx-web-panel/clear_flood/{{a.id}}" style="display:inline">
<button class="small">🌊 Clear</button></form>
<form method="POST" action="/bronx-web-panel/del_account/{{a.id}}" style="display:inline" onsubmit="return confirm('Delete?')">
<button class="danger small">🗑</button></form>
</div></div>
<details><summary>Details</summary>
<pre>Bots: {{a.bots}}
Groups: {{a.groups}}
Error: {{a.last_error or 'none'}}</pre></details>
</div>
{% endfor %}

<h2>🔑 Generate Keys</h2>
<div class="card"><form method="POST" action="/bronx-web-panel/gen_key">
<select name="account_id" required>
{% for a in accounts %}<option value="{{a.id}}">{{a.name}} (#{{a.id}})</option>{% endfor %}
</select>
<div class="row">
<input name="days" type="number" placeholder="Days" value="30" required>
<input name="count" type="number" placeholder="Qty" value="1" required>
<input name="max_usage" type="number" placeholder="Max uses (0=∞)" value="0">
</div>
<input name="note" placeholder="Note (optional)">
<button>Generate</button></form></div>

<h2>🗝 Keys ({{keys|length}})</h2>
<div class="card"><table>
<tr><th>Key</th><th>Acc</th><th>Expires</th><th>Uses</th><th>Active</th><th></th></tr>
{% for k in keys %}
<tr>
<td><code class="copy" onclick="copyText('{{k.key}}')">{{k.key}}</code></td>
<td>#{{k.account_id}}</td>
<td>{{k.expires[:19]}}</td>
<td>{{k.usage_count}}{% if k.max_usage %}/{{k.max_usage}}{% endif %}</td>
<td>{% if k.active %}<span class="badge online">yes</span>{% else %}<span class="badge offline">no</span>{% endif %}</td>
<td>
<form method="POST" action="/bronx-web-panel/toggle_key/{{k.id}}" style="display:inline">
<button class="small">{{ '⏸' if k.active else '▶' }}</button></form>
<form method="POST" action="/bronx-web-panel/del_key/{{k.id}}" style="display:inline" onsubmit="return confirm('Delete?')">
<button class="danger small">🗑</button></form>
</td></tr>
{% endfor %}
</table></div>
</div></body></html>
"""

ADMIN_LOGS = """
<!DOCTYPE html><html><head><meta charset="utf-8"><title>Logs</title>
<style>body{background:#0a0e1a;color:#e2e8f0;font-family:monospace;padding:20px}
h1{color:#38bdf8}a{color:#38bdf8}
.log{background:#1e293b;padding:8px 12px;margin:4px 0;border-radius:6px;font-size:.8rem;border-left:3px solid #334155}
.log.ERROR{border-color:#ef4444;color:#f87171}
.log.WARN{border-color:#fbbf24;color:#fde68a}
.log.INFO{border-color:#10b981}</style></head><body>
<h1>📋 Logs <a href="/bronx-web-panel/dash" style="float:right;font-size:.9rem">← Back</a></h1>
{% for l in logs %}<div class="log {{l.level}}">[{{l.ts[:19]}}] {{l.level}} — {{l.message}}</div>{% endfor %}
</body></html>
"""

ADMIN_HISTORY = """
<!DOCTYPE html><html><head><meta charset="utf-8"><title>History</title>
<style>body{background:#0a0e1a;color:#e2e8f0;font-family:system-ui;padding:20px}
h1{color:#38bdf8}a{color:#38bdf8}
table{width:100%;border-collapse:collapse;margin-top:20px}
th,td{padding:8px;text-align:left;border-bottom:1px solid #334155;font-size:.82rem}
th{color:#38bdf8}
.ok{color:#6ee7b7}.bad{color:#f87171}</style></head><body>
<h1>📜 Command History <a href="/bronx-web-panel/dash" style="float:right;font-size:.9rem">← Back</a></h1>
<table><tr><th>Time</th><th>Acc</th><th>Target</th><th>Command</th><th>Status</th><th>Result</th></tr>
{% for h in history %}
<tr><td>{{h.ts[:19]}}</td><td>#{{h.account_id}}</td><td>{{h.target}}</td>
<td><code>{{h.command}}</code></td>
<td class="{{ 'ok' if h.status=='success' else 'bad' }}">{{h.status}}</td>
<td><small>{{h.result[:120]}}</small></td></tr>
{% endfor %}</table></body></html>
"""


@app.route('/bronx-web-panel', methods=['GET','POST'])
def admin_login():
    if request.method == 'POST':
        if request.form.get('u') == _ADMIN_USER and request.form.get('p') == _ADMIN_PASS:
            session.permanent = True
            session['admin'] = True
            return redirect('/bronx-web-panel/dash')
        return render_template_string(ADMIN_LOGIN, err="Invalid credentials")
    if session.get('admin'):
        return redirect('/bronx-web-panel/dash')
    return render_template_string(ADMIN_LOGIN, err=None)


@app.route('/bronx-web-panel/dash')
def admin_dash():
    if not session.get('admin'): return redirect('/bronx-web-panel')
    con = db()
    accounts = [dict(r) for r in con.execute("SELECT * FROM accounts ORDER BY id DESC").fetchall()]
    keys = [dict(r) for r in con.execute("SELECT * FROM keys ORDER BY id DESC LIMIT 200").fetchall()]
    total_keys = con.execute("SELECT COUNT(*) FROM keys").fetchone()[0]
    active_keys = con.execute("SELECT COUNT(*) FROM keys WHERE active=1 AND expires > ?",
                              (datetime.utcnow().isoformat(),)).fetchone()[0]
    con.close()
    flooded = 0
    for a in accounts:
        ac = CLIENTS.get(a['id'])
        if ac:
            a['status'] = ac.status
            a['last_error'] = ac.last_error
            a['flood_active'] = ac.is_flooded()
            a['flood_remaining'] = ac.flood_remaining()
            if a['flood_active']: flooded += 1
        else:
            a['flood_active'] = False
            a['flood_remaining'] = 0
        a['flood_count'] = a.get('flood_count') or 0
    stats = {"total_accounts": len(accounts),
             "online": sum(1 for a in accounts if a['status']=='online'),
             "flooded": flooded,
             "total_keys": total_keys, "active_keys": active_keys}
    return render_template_string(ADMIN_DASH, accounts=accounts, keys=keys, stats=stats)


@app.route('/bronx-web-panel/logs')
def admin_logs():
    if not session.get('admin'): return redirect('/bronx-web-panel')
    con = db()
    logs = [dict(r) for r in con.execute("SELECT * FROM logs ORDER BY id DESC LIMIT 500").fetchall()]
    con.close()
    return render_template_string(ADMIN_LOGS, logs=logs)


@app.route('/bronx-web-panel/history')
def admin_history():
    if not session.get('admin'): return redirect('/bronx-web-panel')
    con = db()
    history = [dict(r) for r in con.execute("SELECT * FROM cmd_history ORDER BY id DESC LIMIT 200").fetchall()]
    con.close()
    return render_template_string(ADMIN_HISTORY, history=history)


@app.route('/bronx-web-panel/logout')
def admin_logout():
    session.clear()
    return redirect('/bronx-web-panel')


@app.route('/bronx-web-panel/add_account', methods=['POST'])
def add_account():
    if not session.get('admin'): return redirect('/bronx-web-panel')
    try:
        name = request.form['name'].strip()
        api_id = request.form['api_id'].strip()
        api_hash = request.form['api_hash'].strip()
        sess = request.form['session_string'].strip()
        bots = [b.strip() for b in request.form.get('bots','').split(',') if b.strip()]
        groups = [g.strip() for g in request.form.get('groups','').split(',') if g.strip()]
        con = db()
        con.execute("INSERT INTO accounts(name,api_id,api_hash,session_string,bots,groups,status,created) VALUES(?,?,?,?,?,?,?,?)",
                    (name, api_id, api_hash, sess, json.dumps(bots), json.dumps(groups), 'pending', datetime.utcnow().isoformat()))
        con.commit()
        new_id = con.execute("SELECT last_insert_rowid()").fetchone()[0]
        con.close()
        start_account_by_id(new_id)
        flash(f"✅ Account '{name}' added. Wait 20s, refresh.", "success")
    except Exception as e:
        flash(f"❌ Error: {e}", "err")
    return redirect('/bronx-web-panel/dash')


@app.route('/bronx-web-panel/restart_account/<int:aid>', methods=['POST'])
def restart_account(aid):
    if not session.get('admin'): return redirect('/bronx-web-panel')
    start_account_by_id(aid)
    flash(f"🔄 Account #{aid} restarting...", "success")
    return redirect('/bronx-web-panel/dash')


@app.route('/bronx-web-panel/clear_flood/<int:aid>', methods=['POST'])
def clear_flood(aid):
    if not session.get('admin'): return redirect('/bronx-web-panel')
    ac = CLIENTS.get(aid)
    if ac:
        ac.flood_until = 0
        ac._update_db()
    flash(f"🌊 Flood cleared for #{aid}", "success")
    return redirect('/bronx-web-panel/dash')


@app.route('/bronx-web-panel/del_account/<int:aid>', methods=['POST'])
def del_account(aid):
    if not session.get('admin'): return redirect('/bronx-web-panel')
    con = db()
    con.execute("DELETE FROM accounts WHERE id=?", (aid,))
    con.execute("DELETE FROM keys WHERE account_id=?", (aid,))
    con.commit(); con.close()
    CLIENTS.pop(aid, None)
    flash(f"🗑 Account #{aid} deleted", "success")
    return redirect('/bronx-web-panel/dash')


@app.route('/bronx-web-panel/gen_key', methods=['POST'])
def gen_key():
    if not session.get('admin'): return redirect('/bronx-web-panel')
    try:
        acc_id = int(request.form['account_id'])
        days = int(request.form['days'])
        count = int(request.form['count'])
        max_usage = int(request.form.get('max_usage') or 0)
        note = request.form.get('note','')
        exp = (datetime.utcnow() + timedelta(days=days)).isoformat()
        con = db()
        for _ in range(count):
            k = "BRX-" + uuid.uuid4().hex[:24].upper()
            con.execute("INSERT INTO keys(key,account_id,expires,created,note,max_usage) VALUES(?,?,?,?,?,?)",
                        (k, acc_id, exp, datetime.utcnow().isoformat(), note, max_usage))
        con.commit(); con.close()
        flash(f"✅ Generated {count} key(s)", "success")
    except Exception as e:
        flash(f"❌ Error: {e}", "err")
    return redirect('/bronx-web-panel/dash')


@app.route('/bronx-web-panel/toggle_key/<int:kid>', methods=['POST'])
def toggle_key(kid):
    if not session.get('admin'): return redirect('/bronx-web-panel')
    con = db()
    con.execute("UPDATE keys SET active=1-active WHERE id=?", (kid,))
    con.commit(); con.close()
    flash(f"🔄 Key #{kid} toggled", "success")
    return redirect('/bronx-web-panel/dash')


@app.route('/bronx-web-panel/del_key/<int:kid>', methods=['POST'])
def del_key(kid):
    if not session.get('admin'): return redirect('/bronx-web-panel')
    con = db(); con.execute("DELETE FROM keys WHERE id=?", (kid,))
    con.commit(); con.close()
    flash(f"🗑 Key #{kid} deleted", "success")
    return redirect('/bronx-web-panel/dash')


@app.route('/bronx-web-panel/test_cmd/<int:aid>')
def test_cmd(aid):
    """Direct test — bypasses key check."""
    if not session.get('admin'): return jsonify({"error":"auth"}), 401
    target = request.args.get('target','bot')
    cmd = request.args.get('cmd','')
    if not cmd.startswith('/'): cmd = '/' + cmd
    ac = CLIENTS.get(aid)
    if not ac or not ac.ready:
        return jsonify({"error":"account not ready"}), 503
    if ac.is_flooded():
        return jsonify({"error":f"flooded {ac.flood_remaining()}s"}), 429
    targets = pick_targets(ac, target)
    if not targets:
        return jsonify({"error":"no target"}), 400
    tgt = targets[0]
    raw = send_command(ac, tgt, cmd)
    return jsonify({
        "target": str(tgt),
        "command": cmd,
        "raw": raw,
        "flooded": ac.is_flooded(),
        "flood_remaining": ac.flood_remaining()
    })


@app.route('/')
def home():
    return render_template_string(HOMEPAGE)


# ==================== NEW SLASH API ====================
@app.route('/key/<key>/<target_alias>/<command>/<path:value>')
def api_slash(key, target_alias, command, value):
    result, code = process_command(key, target_alias, command, value)
    return jsonify(result), code


# ==================== LEGACY API ====================
@app.route('/<path:full>')
def dynamic_api(full):
    if not full.startswith('key='):
        return jsonify({"error": "Missing key. Format: /key=KEY~group?command=value"}), 400
    rest = full[len('key='):]
    if '?' not in rest:
        return jsonify({"error": "Missing query. Use ?command=value"}), 400
    target_part, query = rest.split('?', 1)
    if '~' in target_part:
        key, target_alias = target_part.split('~', 1)
    elif '&' in target_part:
        key, target_alias = target_part.split('&', 1)
    else:
        key, target_alias = target_part, ''
    if '=' not in query:
        return jsonify({"error": "Query must be command=value"}), 400
    command, value = query.split('=', 1)
    result, code = process_command(key, target_alias, command, value)
    return jsonify(result), code


@app.route('/health')
def health():
    out = []
    for aid, ac in CLIENTS.items():
        out.append({
            "id": aid, "name": ac.name, "status": ac.status,
            "ready": ac.ready, "error": ac.last_error,
            "flooded": ac.is_flooded(),
            "flood_remaining": ac.flood_remaining()
        })
    return jsonify({
        "status": "ok",
        "accounts_total": len(CLIENTS),
        "accounts_online": sum(1 for a in out if a['ready']),
        "accounts_flooded": sum(1 for a in out if a['flooded']),
        "accounts": out
    })


if __name__ == '__main__':
    load_all_accounts()
    time.sleep(3)
    port = int(os.environ.get("PORT", 5000))
    print(f"🚀 Flask on {port}")
    app.run(host='0.0.0.0', port=port, debug=False, use_reloader=False)
