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
from functools import partial

import aiohttp
from flask import (Flask, jsonify, request, render_template_string,
                   redirect, session, flash)
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.errors import SessionPasswordNeededError, PhoneCodeInvalidError

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET", "bronx-secret-xyz-2026-never-share-change-me")
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=7)

# ============ HIDDEN ADMIN CREDENTIALS ============
_ADMIN_USER = "bronx"
_ADMIN_PASS = "850956"

# ============ DB ============
DB_PATH = "bronx.db"

def db_init():
    con = sqlite3.connect(DB_PATH)
    c = con.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS accounts(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT,
        api_id TEXT,
        api_hash TEXT,
        session_string TEXT,
        bots TEXT,
        groups TEXT,
        status TEXT DEFAULT 'pending',
        last_error TEXT,
        created TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS keys(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT UNIQUE,
        account_id INTEGER,
        expires TEXT,
        created TEXT,
        note TEXT,
        active INTEGER DEFAULT 1,
        usage_count INTEGER DEFAULT 0,
        max_usage INTEGER DEFAULT 0
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS logs(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT,
        level TEXT,
        message TEXT
    )""")
    con.commit()
    con.close()

db_init()

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

def log_event(level, msg):
    try:
        con = db()
        con.execute("INSERT INTO logs(ts,level,message) VALUES(?,?,?)",
                    (datetime.utcnow().isoformat(), level, msg[:1000]))
        con.commit(); con.close()
    except:
        pass
    print(f"[{level}] {msg}")

# ============ ACCOUNT CLIENT ============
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

    def _update_db(self):
        try:
            con = db()
            con.execute("UPDATE accounts SET status=?, last_error=? WHERE id=?",
                        (self.status, self.last_error, self.id))
            con.commit(); con.close()
        except:
            pass

    def start(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.status = "connecting"
            self._update_db()
            log_event("INFO", f"[ACC {self.id}:{self.name}] connecting...")
            self.client = TelegramClient(
                StringSession(self.session_string),
                self.api_id, self.api_hash,
                device_model="Bronx",
                system_version="1.0",
                app_version="1.0",
                connection_retries=5,
                retry_delay=2,
                timeout=30,
            )
            self.loop.run_until_complete(self.client.connect())
            authorized = self.loop.run_until_complete(self.client.is_user_authorized())
            if not authorized:
                self.status = "session_invalid"
                self.last_error = "Session is invalid or expired. Generate new session."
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
            log_event("ERROR", f"[ACC {self.id}] {self.last_error}\n{traceback.format_exc()}")

    def run_coro(self, coro):
        if not self.ready or self.loop is None:
            raise RuntimeError(f"Account not ready (status={self.status}, err={self.last_error})")
        return asyncio.run_coroutine_threadsafe(coro, self.loop)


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
    if not row:
        return None
    ac = AccountClient(row)
    CLIENTS[ac.id] = ac
    threading.Thread(target=ac.start, daemon=True).start()
    return ac

# ============ SEND & WAIT ============
async def _send_and_wait(ac: AccountClient, target, command, wait_sec=35):
    try:
        if not ac.client.is_connected():
            await ac.client.connect()
        sent = await ac.client.send_message(target, command)
        result_text = None
        start = time.time()

        @ac.client.on(events.NewMessage(chats=target))
        async def handler(event):
            nonlocal result_text
            if result_text:
                return
            if event.message.out:
                return
            # only consider messages after our sent message
            if event.message.id <= sent.id:
                return
            t = event.message.text or ""
            skip = ["Processing", "Fetching", "⏳", "Please wait", "Searching", "ᴡᴀɪᴛ"]
            if any(k in t for k in skip):
                return
            if ("{" in t and "}" in t) or ("[" in t and "]" in t):
                result_text = t
            elif "SUCCESS" in t or "Details" in t or "Response:" in t:
                result_text = t

        while time.time() - start < wait_sec:
            if result_text:
                break
            await asyncio.sleep(0.7)

        ac.client.remove_event_handler(handler)

        if result_text:
            result_text = result_text.replace("Response:", "").strip()
            return result_text
        return None
    except Exception as e:
        return f"ERROR::{type(e).__name__}: {e}"


def send_command(ac: AccountClient, target, command):
    try:
        fut = ac.run_coro(_send_and_wait(ac, target, command))
        return fut.result(timeout=45)
    except Exception as e:
        return f"ERROR::{type(e).__name__}: {e}"


# ============ CLEANER ============
def clean_result(raw):
    if not raw:
        return raw
    raw = raw.strip()
    start = None
    for i, ch in enumerate(raw):
        if ch in "{[":
            start = i
            break
    if start is None:
        return raw
    end = max(raw.rfind("}"), raw.rfind("]"))
    if end < start:
        return raw
    js = raw[start:end + 1]
    try:
        data = json.loads(js)
    except Exception:
        return js

    def strip(d):
        if isinstance(d, dict):
            d.pop("api_by", None)
            return {k: strip(v) for k, v in d.items()}
        if isinstance(d, list):
            return [strip(x) for x in d]
        return d
    return strip(data)


# ============ KEY VALIDATION ============
def check_key(key):
    con = db()
    row = con.execute("SELECT * FROM keys WHERE key=? AND active=1", (key,)).fetchone()
    if not row:
        con.close()
        return None
    try:
        exp = datetime.fromisoformat(row["expires"])
        if datetime.utcnow() > exp:
            con.close()
            return None
    except Exception:
        con.close()
        return None
    # increment usage
    con.execute("UPDATE keys SET usage_count = usage_count + 1 WHERE key=?", (key,))
    con.commit()
    row = con.execute("SELECT * FROM keys WHERE key=?", (key,)).fetchone()
    con.close()
    return row

# ============ HOME PAGE ============
HOMEPAGE = """
<!DOCTYPE html><html><head><meta charset="utf-8"><title>OSINT API</title>
<style>
body{background:linear-gradient(135deg,#0f172a,#1e1b4b);color:#e2e8f0;font-family:sans-serif;padding:40px;text-align:center;min-height:100vh;margin:0}
h1{background:linear-gradient(90deg,#38bdf8,#c084fc);-webkit-background-clip:text;-webkit-text-fill-color:transparent;font-size:2.8rem}
.card{background:#1e293b;padding:30px;border-radius:12px;max-width:600px;margin:20px auto;border:1px solid #334155}
code{background:#0f172a;padding:6px 12px;border-radius:5px;color:#6ee7b7;display:inline-block;margin:5px}
</style></head><body>
<h1>🔍 OSINT API</h1>
<div class="card">
<p>API Format:</p>
<code>/key=YOURKEY&group?number=6262626262</code><br>
<code>/key=YOURKEY&bot1?num=6262626262</code>
</div>
<p style="color:#64748b;margin-top:40px">Panel: <a href="/bronx-web-panel" style="color:#38bdf8">/bronx-web-panel</a></p>
</body></html>
"""

# ============ ADMIN LOGIN ============
ADMIN_LOGIN = """
<!DOCTYPE html><html><head><meta charset="utf-8"><title>Login</title>
<style>
*{box-sizing:border-box}
body{background:radial-gradient(circle at 20% 20%,#1e1b4b,#0f172a);color:#e2e8f0;font-family:system-ui,sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:20px}
.box{background:rgba(30,41,59,.95);backdrop-filter:blur(20px);padding:50px 40px;border-radius:16px;width:100%;max-width:380px;border:1px solid #334155;box-shadow:0 20px 60px rgba(0,0,0,.5)}
h2{margin:0 0 8px;color:#38bdf8;font-size:1.6rem;text-align:center}
p.sub{text-align:center;color:#94a3b8;font-size:.85rem;margin:0 0 30px}
input{width:100%;padding:14px;margin:8px 0;background:#0f172a;color:#fff;border:1px solid #334155;border-radius:8px;font-size:.95rem}
input:focus{outline:none;border-color:#38bdf8}
button{width:100%;padding:14px;background:linear-gradient(90deg,#38bdf8,#818cf8);color:#0f172a;border:none;border-radius:8px;font-weight:bold;cursor:pointer;font-size:1rem;margin-top:15px}
button:hover{opacity:.9}
.err{color:#f87171;margin-top:15px;font-size:.85rem;text-align:center;background:#450a0a;padding:10px;border-radius:6px}
</style></head>
<body><div class="box">
<h2>🔐 Admin Panel</h2>
<p class="sub">Enter credentials to continue</p>
<form method="POST">
<input name="u" placeholder="Username" required autofocus>
<input name="p" type="password" placeholder="Password" required>
<button>Sign In</button>
</form>
{% if err %}<div class="err">{{err}}</div>{% endif %}
</div></body></html>
"""

# ============ ADMIN DASH ============
ADMIN_DASH = """
<!DOCTYPE html><html><head><meta charset="utf-8"><title>Admin Panel</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#0a0e1a;color:#e2e8f0;font-family:system-ui,sans-serif;line-height:1.5}
.header{background:linear-gradient(90deg,#1e293b,#312e81);padding:15px 30px;display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid #334155;position:sticky;top:0;z-index:100}
.header h1{font-size:1.3rem;background:linear-gradient(90deg,#38bdf8,#c084fc);-webkit-background-clip:text;-webkit-text-fill-color:transparent}
.header .nav a{color:#38bdf8;text-decoration:none;margin-left:20px;font-size:.9rem}
.header .nav a.logout{color:#f87171}
.container{max-width:1200px;margin:0 auto;padding:25px}
h2{color:#38bdf8;font-size:1.15rem;margin:30px 0 12px;padding-left:10px;border-left:3px solid #38bdf8}
.card{background:rgba(30,41,59,.6);border:1px solid #334155;border-radius:12px;padding:20px;margin-bottom:15px;backdrop-filter:blur(10px)}
input,textarea,select{width:100%;padding:11px;margin:5px 0;background:#0f172a;color:#fff;border:1px solid #334155;border-radius:7px;font-size:.9rem;font-family:inherit}
input:focus,textarea:focus,select:focus{outline:none;border-color:#38bdf8;box-shadow:0 0 0 3px rgba(56,189,248,.15)}
textarea{font-family:monospace;resize:vertical}
button{padding:10px 22px;background:linear-gradient(90deg,#38bdf8,#818cf8);color:#0f172a;border:none;border-radius:7px;font-weight:600;cursor:pointer;font-size:.9rem;transition:.2s}
button:hover{transform:translateY(-1px);box-shadow:0 4px 12px rgba(56,189,248,.3)}
button.danger{background:#ef4444;color:#fff}
button.small{padding:6px 12px;font-size:.8rem}
table{width:100%;border-collapse:collapse;margin-top:10px}
th,td{padding:10px;text-align:left;border-bottom:1px solid #334155;font-size:.85rem}
th{color:#38bdf8;font-weight:600;text-transform:uppercase;font-size:.75rem;letter-spacing:.5px}
tr:hover{background:rgba(56,189,248,.04)}
.badge{display:inline-block;padding:3px 10px;border-radius:12px;font-size:.72rem;font-weight:600}
.badge.online{background:#064e3b;color:#6ee7b7}
.badge.offline{background:#450a0a;color:#f87171}
.badge.connecting{background:#422006;color:#fbbf24}
.badge.pending{background:#1e293b;color:#94a3b8}
code{background:#0f172a;padding:4px 8px;border-radius:5px;font-family:monospace;font-size:.82rem;color:#6ee7b7}
pre{background:#0f172a;padding:12px;border-radius:7px;overflow-x:auto;font-size:.8rem;color:#6ee7b7;border:1px solid #334155}
.row{display:flex;gap:10px}.row>*{flex:1}
.flash{background:#064e3b;color:#6ee7b7;padding:12px 18px;border-radius:8px;margin-bottom:15px;border:1px solid #10b981}
.flash.err{background:#450a0a;color:#f87171;border-color:#ef4444}
.stat-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin-bottom:20px}
.stat{background:linear-gradient(135deg,#1e293b,#1e1b4b);border:1px solid #334155;border-radius:10px;padding:18px;text-align:center}
.stat .num{font-size:2rem;font-weight:700;background:linear-gradient(90deg,#38bdf8,#c084fc);-webkit-background-clip:text;-webkit-text-fill-color:transparent}
.stat .lbl{color:#94a3b8;font-size:.8rem;margin-top:4px}
details{margin-top:8px}summary{cursor:pointer;color:#94a3b8;font-size:.85rem}
.copy{cursor:pointer;color:#38bdf8;font-size:.75rem}
</style>
<script>
function copyText(t){navigator.clipboard.writeText(t);alert('Copied: '+t)}
</script>
</head><body>
<div class="header">
<h1>🔍 Bronx Admin</h1>
<div class="nav">
<a href="/bronx-web-panel/dash">Dashboard</a>
<a href="/bronx-web-panel/logs">Logs</a>
<a href="/health" target="_blank">Health</a>
<a href="/bronx-web-panel/logout" class="logout">Logout</a>
</div>
</div>

<div class="container">
{% with messages = get_flashed_messages(with_categories=true) %}
{% for cat,msg in messages %}<div class="flash {{cat}}">{{msg}}</div>{% endfor %}
{% endwith %}

<div class="stat-grid">
<div class="stat"><div class="num">{{stats.total_accounts}}</div><div class="lbl">Total Accounts</div></div>
<div class="stat"><div class="num">{{stats.online}}</div><div class="lbl">Online</div></div>
<div class="stat"><div class="num">{{stats.total_keys}}</div><div class="lbl">Total Keys</div></div>
<div class="stat"><div class="num">{{stats.active_keys}}</div><div class="lbl">Active Keys</div></div>
</div>

<h2>➕ Add Account</h2>
<div class="card">
<form method="POST" action="/bronx-web-panel/add_account">
<input name="name" placeholder="Account name (e.g. main, backup)" required>
<div class="row">
<input name="api_id" placeholder="API_ID (e.g. 385573)" required>
<input name="api_hash" placeholder="API_HASH" required>
</div>
<textarea name="session_string" placeholder="SESSION_STRING" rows="3" required></textarea>
<textarea name="bots" placeholder="Bots (comma separated): @SSOSINTBOT,@OtherBot" rows="2"></textarea>
<textarea name="groups" placeholder="Groups (comma separated): -1004331274960,-100xxx" rows="2"></textarea>
<button>Add Account</button>
</form>
</div>

<h2>👥 Accounts ({{accounts|length}})</h2>
{% for a in accounts %}
<div class="card">
<div style="display:flex;justify-content:space-between;align-items:center">
<div><b>#{{a.id}} — {{a.name}}</b>
<span class="badge {{a.status}}">{{a.status}}</span></div>
<div>
<form method="POST" action="/bronx-web-panel/restart_account/{{a.id}}" style="display:inline">
<button class="small">🔄 Restart</button></form>
<form method="POST" action="/bronx-web-panel/del_account/{{a.id}}" style="display:inline" onsubmit="return confirm('Delete account?')">
<button class="danger small">🗑 Delete</button></form>
</div>
</div>
<details><summary>Show details</summary>
<pre>Bots: {{a.bots}}
Groups: {{a.groups}}
Last Error: {{a.last_error or 'none'}}</pre>
</details>
</div>
{% endfor %}

<h2>🔑 Generate Keys</h2>
<div class="card">
<form method="POST" action="/bronx-web-panel/gen_key">
<select name="account_id" required>
{% for a in accounts %}<option value="{{a.id}}">{{a.name}} (#{{a.id}})</option>{% endfor %}
</select>
<div class="row">
<input name="days" type="number" placeholder="Expire in days" value="30" required>
<input name="count" type="number" placeholder="Quantity" value="1" required>
</div>
<input name="note" placeholder="Note (optional)">
<button>Generate Keys</button>
</form>
</div>

<h2>🗝 Keys ({{keys|length}})</h2>
<div class="card">
<table><tr><th>Key</th><th>Acc</th><th>Expires</th><th>Uses</th><th>Active</th><th>Actions</th></tr>
{% for k in keys %}
<tr>
<td><code class="copy" onclick="copyText('{{k.key}}')">{{k.key}}</code></td>
<td>#{{k.account_id}}</td>
<td>{{k.expires[:19]}}</td>
<td>{{k.usage_count}}/{{k.max_usage if k.max_usage>0 else '∞'}}</td>
<td>{% if k.active %}<span class="badge online">yes</span>{% else %}<span class="badge offline">no</span>{% endif %}</td>
<td>
<form method="POST" action="/bronx-web-panel/toggle_key/{{k.id}}" style="display:inline">
<button class="small">{{ '⏸' if k.active else '▶' }}</button></form>
<form method="POST" action="/bronx-web-panel/del_key/{{k.id}}" style="display:inline" onsubmit="return confirm('Delete key?')">
<button class="danger small">🗑</button></form>
</td>
</tr>
{% endfor %}
</table>
</div>
</div>
</body></html>
"""

ADMIN_LOGS = """
<!DOCTYPE html><html><head><meta charset="utf-8"><title>Logs</title>
<style>body{background:#0a0e1a;color:#e2e8f0;font-family:monospace;padding:20px}
h1{color:#38bdf8}a{color:#38bdf8}
.log{background:#1e293b;padding:8px 12px;margin:4px 0;border-radius:6px;font-size:.8rem;border-left:3px solid #334155}
.log.ERROR{border-color:#ef4444;color:#f87171}
.log.INFO{border-color:#10b981}</style></head><body>
<h1>📋 Logs <a href="/bronx-web-panel/dash" style="float:right;font-size:.9rem">← Back</a></h1>
{% for l in logs %}<div class="log {{l.level}}">[{{l.ts[:19]}}] {{l.level}} — {{l.message}}</div>{% endfor %}
</body></html>
"""

# ============ ADMIN ROUTES ============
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
    if not session.get('admin'):
        return redirect('/bronx-web-panel')
    con = db()
    accounts = [dict(r) for r in con.execute("SELECT * FROM accounts ORDER BY id DESC").fetchall()]
    keys = [dict(r) for r in con.execute("SELECT * FROM keys ORDER BY id DESC LIMIT 300").fetchall()]
    total_keys = con.execute("SELECT COUNT(*) FROM keys").fetchone()[0]
    active_keys = con.execute("SELECT COUNT(*) FROM keys WHERE active=1 AND expires > ?",
                              (datetime.utcnow().isoformat(),)).fetchone()[0]
    con.close()
    for a in accounts:
        ac = CLIENTS.get(a['id'])
        if ac:
            a['status'] = ac.status
            a['last_error'] = ac.last_error
            a['ready'] = ac.ready
    online = sum(1 for a in accounts if a.get('ready'))
    stats = {"total_accounts": len(accounts), "online": online,
             "total_keys": total_keys, "active_keys": active_keys}
    return render_template_string(ADMIN_DASH, accounts=accounts, keys=keys, stats=stats)

@app.route('/bronx-web-panel/logs')
def admin_logs():
    if not session.get('admin'):
        return redirect('/bronx-web-panel')
    con = db()
    logs = [dict(r) for r in con.execute("SELECT * FROM logs ORDER BY id DESC LIMIT 500").fetchall()]
    con.close()
    return render_template_string(ADMIN_LOGS, logs=logs)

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
        flash(f"✅ Account '{name}' added. Check status after few seconds.", "success")
    except Exception as e:
        flash(f"❌ Error: {e}", "err")
    return redirect('/bronx-web-panel/dash')

@app.route('/bronx-web-panel/restart_account/<int:aid>', methods=['POST'])
def restart_account(aid):
    if not session.get('admin'): return redirect('/bronx-web-panel')
    old = CLIENTS.get(aid)
    if old:
        try:
            if old.loop and old.client:
                fut = asyncio.run_coroutine_threadsafe(old.client.disconnect(), old.loop)
                fut.result(timeout=5)
        except:
            pass
    start_account_by_id(aid)
    flash(f"🔄 Account #{aid} restarting...", "success")
    return redirect('/bronx-web-panel/dash')

@app.route('/bronx-web-panel/del_account/<int:aid>', methods=['POST'])
def del_account(aid):
    if not session.get('admin'): return redirect('/bronx-web-panel')
    con = db(); con.execute("DELETE FROM accounts WHERE id=?", (aid,))
    con.execute("DELETE FROM keys WHERE account_id=?", (aid,))
    con.commit(); con.close()
    flash(f"🗑 Account #{aid} deleted", "success")
    return redirect('/bronx-web-panel/dash')

@app.route('/bronx-web-panel/gen_key', methods=['POST'])
def gen_key():
    if not session.get('admin'): return redirect('/bronx-web-panel')
    try:
        acc_id = int(request.form['account_id'])
        days = int(request.form['days'])
        count = int(request.form['count'])
        note = request.form.get('note','')
        exp = (datetime.utcnow() + timedelta(days=days)).isoformat()
        con = db()
        for _ in range(count):
            k = "BRX-" + uuid.uuid4().hex[:24].upper()
            con.execute("INSERT INTO keys(key,account_id,expires,created,note) VALUES(?,?,?,?,?)",
                        (k,acc_id,exp,datetime.utcnow().isoformat(),note))
        con.commit(); con.close()
        flash(f"✅ Generated {count} key(s) for account #{acc_id}", "success")
    except Exception as e:
        flash(f"❌ Error: {e}", "err")
    return redirect('/bronx-web-panel/dash')

@app.route('/bronx-web-panel/toggle_key/<int:kid>', methods=['POST'])
def toggle_key(kid):
    if not session.get('admin'): return redirect('/bronx-web-panel')
    con = db()
    con.execute("UPDATE keys SET active = 1 - active WHERE id=?", (kid,))
    con.commit(); con.close()
    flash(f"🔄 Key #{kid} toggled", "success")
    return redirect('/bronx-web-panel/dash')

@app.route('/bronx-web-panel/del_key/<int:kid>', methods=['POST'])
def del_key(kid):
    if not session.get('admin'): return redirect('/bronx-web-panel')
    con = db(); con.execute("DELETE FROM keys WHERE id=?", (kid,)); con.commit(); con.close()
    flash(f"🗑 Key #{kid} deleted", "success")
    return redirect('/bronx-web-panel/dash')

# ============ HOMEPAGE ============
@app.route('/')
def home():
    return render_template_string(HOMEPAGE)

# ============ MAIN API ============
@app.route('/<path:full>')
def dynamic_api(full):
    if not full.startswith('key='):
        return jsonify({"error": "Missing key. Format: /key=YOURKEY~group?command=value"}), 400

    rest = full[len('key='):]
    if '?' not in rest:
        return jsonify({"error": "Missing query. Use ?command=value"}), 400
    target_part, query = rest.split('?', 1)

    # Support BOTH '~' (new safe separator) and '&' (legacy)
    if '~' in target_part:
        key, target_alias = target_part.split('~', 1)
    elif '&' in target_part:
        key, target_alias = target_part.split('&', 1)
    else:
        key, target_alias = target_part, ''

    if '=' not in query:
        return jsonify({"error": "Query must be command=value"}), 400
    command, value = query.split('=', 1)

    row = check_key(key)
    if not row:
        return jsonify({"error": "Invalid or expired key"}), 401

    ac = CLIENTS.get(row['account_id'])
    if not ac or not ac.ready:
        err = ac.last_error if ac else "Account not loaded"
        return jsonify({"error": f"Account not ready: {err}"}), 503

    tgt = None
    if target_alias.startswith('group'):
        if not ac.groups:
            return jsonify({"error": "No group configured"}), 400
        idx = 0
        m = re.match(r'group(\d*)', target_alias)
        if m and m.group(1):
            idx = int(m.group(1)) - 1
        tgt = ac.groups[idx] if 0 <= idx < len(ac.groups) else ac.groups[0]
        try: tgt = int(tgt)
        except: pass
    elif target_alias.startswith('bot'):
        if not ac.bots:
            return jsonify({"error": "No bot configured"}), 400
        idx = 0
        m = re.match(r'bot(\d*)', target_alias)
        if m and m.group(1):
            idx = int(m.group(1)) - 1
        tgt = ac.bots[idx] if 0 <= idx < len(ac.bots) else ac.bots[0]
    else:
        if ac.groups:
            tgt = ac.groups[0]
            try: tgt = int(tgt)
            except: pass
        elif ac.bots:
            tgt = ac.bots[0]
        else:
            return jsonify({"error": "No target configured"}), 400

    full_command = f"/{command} {value}"
    raw = send_command(ac, tgt, full_command)
    if raw is None:
        return jsonify({"error": "Timeout, no response from bot"}), 504
    if raw.startswith("ERROR::"):
        return jsonify({"error": raw[7:]}), 500

    cleaned = clean_result(raw)
    return jsonify({
        "command": full_command,
        "target": str(tgt),
        "status": "success",
        "data": cleaned
    })

@app.route('/health')
def health():
    con = db()
    total = con.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
    con.close()
    online_list = []
    for aid, ac in CLIENTS.items():
        online_list.append({"id": aid, "name": ac.name, "status": ac.status,
                            "ready": ac.ready, "error": ac.last_error})
    return jsonify({
        "status": "ok",
        "accounts_total": total,
        "accounts_online": sum(1 for a in online_list if a['ready']),
        "accounts": online_list
    })

# ============ BOOT ============
if __name__ == '__main__':
    load_all_accounts()
    time.sleep(3)
    port = int(os.environ.get("PORT", 5000))
    print(f"🚀 Flask on {port}")
    app.run(host='0.0.0.0', port=port, debug=False, use_reloader=False)
