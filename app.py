import asyncio
import os
import re
import json
import time
import random
import threading
import uuid
import sqlite3
from datetime import datetime, timedelta
import aiohttp
from flask import Flask, jsonify, request, render_template_string, redirect, session
from telethon import TelegramClient, events
from telethon.sessions import StringSession

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET", "bronx-secret-xyz-2026-never-share")

# ============ HIDDEN ADMIN CREDENTIALS (not exposed anywhere) ============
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
        bots TEXT,      -- JSON list
        groups TEXT,    -- JSON list
        created TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS keys(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT UNIQUE,
        account_id INTEGER,
        expires TEXT,
        created TEXT,
        note TEXT,
        active INTEGER DEFAULT 1
    )""")
    con.commit()
    con.close()

db_init()

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

# ============ CLIENT MANAGER (multi-account) ============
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

    def start(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.client = TelegramClient(StringSession(self.session_string), self.api_id, self.api_hash)
            self.loop.run_until_complete(self.client.connect())
            if not self.loop.run_until_complete(self.client.is_user_authorized()):
                print(f"[ACC {self.id}] session invalid")
                return
            self.ready = True
            print(f"[ACC {self.id}] connected")
            self.loop.run_forever()
        except Exception as e:
            print(f"[ACC {self.id}] error: {e}")

    def run_coro(self, coro):
        if not self.ready or self.loop is None:
            raise RuntimeError("Account not ready")
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return fut

CLIENTS = {}  # account_id -> AccountClient

def load_all_accounts():
    con = db()
    rows = con.execute("SELECT * FROM accounts").fetchall()
    con.close()
    for row in rows:
        ac = AccountClient(row)
        CLIENTS[ac.id] = ac
        t = threading.Thread(target=ac.start, daemon=True)
        t.start()

# ============ SEND TO BOT / GROUP (generic) ============
async def _send_and_wait(ac: AccountClient, target, command, wait_sec=30):
    try:
        if not ac.client.is_connected():
            await ac.client.connect()
        await ac.client.send_message(target, command)
        result_text = None
        start = time.time()

        @ac.client.on(events.NewMessage(chats=target))
        async def handler(event):
            nonlocal result_text
            if result_text:
                return
            if event.message.out:
                return
            t = event.message.text or ""
            skip = ["Processing", "Fetching", "⏳", "Please wait", "Searching"]
            if any(k in t for k in skip):
                return
            if "{" in t and "}" in t:
                result_text = t
            elif "[" in t and "]" in t:
                result_text = t
            elif "SUCCESS" in t or "Details" in t or "Response:" in t:
                result_text = t

        while time.time() - start < wait_sec:
            if result_text:
                break
            await asyncio.sleep(1)

        ac.client.remove_event_handler(handler)

        if result_text:
            # strip "Response:" prefix
            result_text = result_text.replace("Response:", "").strip()
            return result_text
        return None
    except Exception as e:
        return f"ERROR::{e}"


def send_command(ac: AccountClient, target, command):
    """Sync wrapper to be called from Flask thread."""
    fut = ac.run_coro(_send_and_wait(ac, target, command))
    try:
        return fut.result(timeout=40)
    except Exception as e:
        return f"ERROR::{e}"


# ============ CLEANER: remove api_by & non-json noise ============
def clean_result(raw):
    if not raw:
        return raw
    # Extract JSON from text
    raw = raw.strip()
    # Try to find first { or [
    start = None
    for i, ch in enumerate(raw):
        if ch in "{[":
            start = i
            break
    if start is None:
        return raw
    # Find matching end (last } or ])
    end = max(raw.rfind("}"), raw.rfind("]"))
    if end < start:
        return raw
    js = raw[start:end + 1]
    try:
        data = json.loads(js)
    except Exception:
        return js
    # Remove api_by everywhere
    def strip(d):
        if isinstance(d, dict):
            d.pop("api_by", None)
            return {k: strip(v) for k, v in d.items()}
        if isinstance(d, list):
            return [strip(x) for x in d]
        return d
    data = strip(data)
    return data


# ============ KEY VALIDATION ============
def check_key(key):
    con = db()
    row = con.execute("SELECT * FROM keys WHERE key=? AND active=1", (key,)).fetchone()
    con.close()
    if not row:
        return None
    try:
        exp = datetime.fromisoformat(row["expires"])
        if datetime.utcnow() > exp:
            return None
    except Exception:
        return None
    return row


# ============ HTML: Homepage ============
HOMEPAGE = """
<!DOCTYPE html><html><head><meta charset="utf-8"><title>OSINT API</title>
<style>body{background:#0f172a;color:#e2e8f0;font-family:sans-serif;padding:40px;text-align:center}
h1{background:linear-gradient(90deg,#38bdf8,#c084fc);-webkit-background-clip:text;-webkit-text-fill-color:transparent}
code{background:#1e293b;padding:6px 10px;border-radius:5px}</style></head>
<body><h1>🔍 OSINT API</h1>
<p>Use: <code>/key=YOURKEY&group?number=6262626262</code></p>
<p>or <code>/key=YOURKEY&bot1?num=6262626262</code></p>
<p>Panel: <code>/bronx-web-panel</code></p></body></html>
"""

# ============ HTML: Admin Panel ============
ADMIN_LOGIN = """
<!DOCTYPE html><html><head><meta charset="utf-8"><title>Login</title>
<style>body{background:#0f172a;color:#e2e8f0;font-family:sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
.box{background:#1e293b;padding:40px;border-radius:12px;width:340px;border:1px solid #334155}
input{width:100%;padding:12px;margin:8px 0;background:#0f172a;color:#fff;border:1px solid #334155;border-radius:6px;box-sizing:border-box}
button{width:100%;padding:12px;background:#38bdf8;color:#0f172a;border:none;border-radius:6px;font-weight:bold;cursor:pointer;margin-top:10px}
h2{margin:0 0 20px;color:#38bdf8}.err{color:#f87171;margin-top:10px;font-size:.9rem}</style></head>
<body><div class="box"><h2>🔐 Admin Panel</h2>
<form method="POST"><input name="u" placeholder="Username" required><input name="p" type="password" placeholder="Password" required><button>Login</button></form>
{% if err %}<div class="err">{{err}}</div>{% endif %}</div></body></html>
"""

ADMIN_DASH = """
<!DOCTYPE html><html><head><meta charset="utf-8"><title>Admin</title>
<style>
body{background:#0f172a;color:#e2e8f0;font-family:sans-serif;padding:20px;margin:0}
h1{color:#38bdf8}h2{color:#c084fc;border-left:3px solid #c084fc;padding-left:10px;margin-top:30px}
.card{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:20px;margin-bottom:15px}
input,textarea,select{width:100%;padding:10px;margin:5px 0;background:#0f172a;color:#fff;border:1px solid #334155;border-radius:6px;box-sizing:border-box;font-family:monospace}
button{padding:10px 20px;background:#38bdf8;color:#0f172a;border:none;border-radius:6px;font-weight:bold;cursor:pointer;margin-top:8px}
button.danger{background:#ef4444;color:#fff}
table{width:100%;border-collapse:collapse;margin-top:10px}
th,td{padding:8px;text-align:left;border-bottom:1px solid #334155;font-size:.85rem}
th{color:#38bdf8}pre{background:#0f172a;padding:10px;border-radius:6px;overflow-x:auto;font-size:.8rem;color:#6ee7b7}
.row{display:flex;gap:10px}.row>*{flex:1}
a.logout{color:#f87171;float:right}
</style></head><body>
<h1>🔍 Bronx Admin Panel <a class="logout" href="/bronx-web-panel/logout">Logout</a></h1>

<h2>➕ Add Account (API ID / HASH / SESSION)</h2>
<div class="card">
<form method="POST" action="/bronx-web-panel/add_account">
<input name="name" placeholder="Account Name (e.g. acc1)" required>
<div class="row"><input name="api_id" placeholder="API_ID" required><input name="api_hash" placeholder="API_HASH" required></div>
<textarea name="session_string" placeholder="SESSION_STRING" rows="3" required></textarea>
<textarea name="bots" placeholder="Bot usernames (comma separated): @bot1,@bot2" rows="2"></textarea>
<textarea name="groups" placeholder="Group IDs / links (comma separated): -100123,-100456" rows="2"></textarea>
<button>Add Account</button>
</form>
</div>

<h2>👥 Accounts ({{accounts|length}})</h2>
{% for a in accounts %}
<div class="card">
<b>#{{a.id}} — {{a.name}}</b> 
{% if a.ready %}<span style="color:#6ee7b7">● online</span>{% else %}<span style="color:#f87171">● offline</span>{% endif %}
<pre>bots: {{a.bots}} | groups: {{a.groups}}</pre>
<form method="POST" action="/bronx-web-panel/del_account/{{a.id}}" style="display:inline">
<button class="danger">Delete</button></form>
</div>
{% endfor %}

<h2>🔑 Generate Key</h2>
<div class="card">
<form method="POST" action="/bronx-web-panel/gen_key">
<select name="account_id" required>
{% for a in accounts %}<option value="{{a.id}}">{{a.name}}</option>{% endfor %}
</select>
<div class="row">
<input name="days" type="number" placeholder="Expire in days (e.g. 30)" value="30" required>
<input name="count" type="number" placeholder="How many keys?" value="1" required>
</div>
<input name="note" placeholder="Note (optional)">
<button>Generate</button>
</form>
</div>

<h2>🗝 Keys ({{keys|length}})</h2>
<div class="card">
<table><tr><th>Key</th><th>Account</th><th>Expires</th><th>Active</th><th></th></tr>
{% for k in keys %}
<tr><td><code>{{k.key}}</code></td><td>{{k.account_id}}</td><td>{{k.expires}}</td><td>{{k.active}}</td>
<td><form method="POST" action="/bronx-web-panel/del_key/{{k.id}}"><button class="danger">X</button></form></td></tr>
{% endfor %}
</table>
</div>
</body></html>
"""

# ============ ADMIN ROUTES ============
@app.route('/bronx-web-panel', methods=['GET','POST'])
def admin_login():
    if request.method == 'POST':
        if request.form.get('u') == _ADMIN_USER and request.form.get('p') == _ADMIN_PASS:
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
    accounts = [dict(r) for r in con.execute("SELECT * FROM accounts").fetchall()]
    keys = [dict(r) for r in con.execute("SELECT * FROM keys ORDER BY id DESC LIMIT 200").fetchall()]
    con.close()
    for a in accounts:
        ac = CLIENTS.get(a['id'])
        a['ready'] = ac.ready if ac else False
    return render_template_string(ADMIN_DASH, accounts=accounts, keys=keys)

@app.route('/bronx-web-panel/logout')
def admin_logout():
    session.clear()
    return redirect('/bronx-web-panel')

@app.route('/bronx-web-panel/add_account', methods=['POST'])
def add_account():
    if not session.get('admin'): return redirect('/bronx-web-panel')
    name = request.form['name']
    api_id = request.form['api_id']
    api_hash = request.form['api_hash']
    sess = request.form['session_string']
    bots = [b.strip() for b in request.form.get('bots','').split(',') if b.strip()]
    groups = [g.strip() for g in request.form.get('groups','').split(',') if g.strip()]
    con = db()
    con.execute("INSERT INTO accounts(name,api_id,api_hash,session_string,bots,groups,created) VALUES(?,?,?,?,?,?,?)",
                (name,api_id,api_hash,sess,json.dumps(bots),json.dumps(groups),datetime.utcnow().isoformat()))
    con.commit()
    new_id = con.execute("SELECT last_insert_rowid()").fetchone()[0]
    con.close()
    row = db().execute("SELECT * FROM accounts WHERE id=?", (new_id,)).fetchone()
    ac = AccountClient(row); CLIENTS[ac.id] = ac
    threading.Thread(target=ac.start, daemon=True).start()
    return redirect('/bronx-web-panel/dash')

@app.route('/bronx-web-panel/del_account/<int:aid>', methods=['POST'])
def del_account(aid):
    if not session.get('admin'): return redirect('/bronx-web-panel')
    con = db(); con.execute("DELETE FROM accounts WHERE id=?", (aid,)); con.commit(); con.close()
    return redirect('/bronx-web-panel/dash')

@app.route('/bronx-web-panel/gen_key', methods=['POST'])
def gen_key():
    if not session.get('admin'): return redirect('/bronx-web-panel')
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
    return redirect('/bronx-web-panel/dash')

@app.route('/bronx-web-panel/del_key/<int:kid>', methods=['POST'])
def del_key(kid):
    if not session.get('admin'): return redirect('/bronx-web-panel')
    con = db(); con.execute("DELETE FROM keys WHERE id=?", (kid,)); con.commit(); con.close()
    return redirect('/bronx-web-panel/dash')


# ============ HOMEPAGE ============
@app.route('/')
def home():
    return render_template_string(HOMEPAGE)

# ============ MAIN DYNAMIC API ============
# Formats:
#   /key=KEY&group?number=6262626262   -> sends "/number 6262626262" to account's group
#   /key=KEY&bot1?num=6262626262       -> sends "/num 6262626262" to account's bot #1
#   /key=KEY&bot?num=...               -> bot #0
#   /key=KEY?number=6262626262         -> default (first bot or group)
@app.route('/<path:full>')
def dynamic_api(full):
    if not full.startswith('key='):
        return jsonify({"error": "Missing key. Format: /key=YOURKEY&group?command=value"}), 400

    # split key & target & query
    rest = full[len('key='):]
    if '?' not in rest:
        return jsonify({"error": "Missing query. Use ?command=value"}), 400
    target_part, query = rest.split('?', 1)
    # target_part e.g. "ABC123&group" or "ABC123&bot1" or just "ABC123"
    if '&' in target_part:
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
        return jsonify({"error": "Account not ready"}), 503

    # decide target
    tgt = None
    if target_alias.startswith('group'):
        if not ac.groups:
            return jsonify({"error": "No group configured"}), 400
        # group or group1 or group2 ...
        idx = 0
        m = re.match(r'group(\d*)', target_alias)
        if m and m.group(1):
            idx = int(m.group(1)) - 1
        tgt = ac.groups[idx] if 0 <= idx < len(ac.groups) else ac.groups[0]
        try:
            tgt = int(tgt)
        except:
            pass
    elif target_alias.startswith('bot'):
        if not ac.bots:
            return jsonify({"error": "No bot configured"}), 400
        idx = 0
        m = re.match(r'bot(\d*)', target_alias)
        if m and m.group(1):
            idx = int(m.group(1)) - 1
        tgt = ac.bots[idx] if 0 <= idx < len(ac.bots) else ac.bots[0]
    else:
        # default: group if exists else bot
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
        "target": tgt,
        "status": "success",
        "data": cleaned
    })


@app.route('/health')
def health():
    return jsonify({
        "status": "ok",
        "accounts_online": sum(1 for a in CLIENTS.values() if a.ready),
        "accounts_total": len(CLIENTS)
    })


# ============ BOOT ============
if __name__ == '__main__':
    load_all_accounts()
    time.sleep(5)
    port = int(os.environ.get("PORT", 5000))
    print(f"🚀 Flask on {port}")
    app.run(host='0.0.0.0', port=port, debug=False, use_reloader=False)
