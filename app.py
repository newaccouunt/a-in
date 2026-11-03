import asyncio
import os
import re
import json
import time
import random
import threading
import aiohttp
from flask import Flask, jsonify, request, render_template_string
from telethon import TelegramClient, events
from telethon.sessions import StringSession

app = Flask(__name__)

# ================= CONFIG (Render Env Variables) =================
API_ID = int(os.environ.get("API_ID", 38557053))
API_HASH = os.environ.get("API_HASH", "eae043df6ea1beec8bd9c034fd8474e2")
SESSION_STRING = os.environ.get("SESSION_STRING", "1BVtsOHIBu3flfcHjlNfS9GGEucUl9zpxrIyEXk3vgfhSNQThv0IK9NtctYEiMgpLezDgjgfi5BH_f0AZNN-jOWN_43UaxQr8LyuMgDZDUxfijCyQTHXJP-wWrjxq8qjeoLB2kv2GbNQsJCQNfwhzrxJp2yx1fxV8ij9t2M8Gmv_NB9sk8v2YhNQ5HQ_zXqe_VyAp0QEPFyblw4pdfG9pMUFyu2MSYrHL4IC7ue4p8YQP-7WjePw5alfB5p7Zgo1btXo1DVgg0g29FWXaua48Eb-Fj49VS8IfK4hrQnR1CECQu5h3bpTZ9ggmkp1NktQsDvdTK1MzcaHA2TqcTFRCTCDbB21_NPM=")
GROUP_ID = int(os.environ.get("GROUP_ID", -1004331274960))


import asyncio
import os
import re
import json
import time
import random
import threading
import aiohttp
from flask import Flask, jsonify, request, render_template_string
from telethon import TelegramClient, events
from telethon.sessions import StringSession

app = Flask(__name__)

# ================= CONFIG (Render Env Variables) =================
API_ID = int(os.environ.get("API_ID", 38557053))
API_HASH = os.environ.get("API_HASH", "eae043df6ea1beec8bd9c034fd8474e2")
SESSION_STRING = os.environ.get("SESSION_STRING", "1BVtsOHIBu3flfcHjlNfS9GGEucUl9zpxrIyEXk3vgfhSNQThv0IK9NtctYEiMgpLezDgjgfi5BH_f0AZNN-jOWN_43UaxQr8LyuMgDZDUxfijCyQTHXJP-wWrjxq8qjeoLB2kv2GbNQsJCQNfwhzrxJp2yx1fxV8ij9t2M8Gmv_NB9sk8v2YhNQ5HQ_zXqe_VyAp0QEPFyblw4pdfG9pMUFyu2MSYrHL4IC7ue4p8YQP-7WjePw5alfB5p7Zgo1btXo1DVgg0g29FWXaua48Eb-Fj49VS8IfK4hrQnR1CECQu5h3bpTZ9ggmkp1NktQsDvdTK1MzcaHA2TqcTFRCTCDbB21_NPM=")
BOT_USERNAME = os.environ.get("BOT_USERNAME", "@SandhanIndiaBot")
GROUP_ID = int(os.environ.get("GROUP_ID", -1003736621633))

client = None
telethon_loop = None
active_proxy = None

# ================= PROXY FETCHER =================
PROXY_SOURCES = [
    "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=10000&country=all&ssl=all&anonymity=all",
    "https://api.proxyscrape.com/v4/free-proxy-list/get?request=displayproxies&protocol=http&timeout=10000",
    "https://api.proxyscrape.com/?request=displayproxies&proxytype=http",
    "https://www.proxy-list.download/api/v1/get?type=http",
    "http://pubproxy.com/api/proxy?limit=50&format=txt&http=true",
    "https://raw.githubusercontent.com/TheSpeedX/SOCKS-List/master/http.txt",
    "https://raw.githubusercontent.com/ShiftyTR/Proxy-List/master/http.txt",
    "https://raw.githubusercontent.com/opsxcq/proxy-list/master/list.txt",
    "https://raw.githubusercontent.com/almighty-uncle/Proxy-List/main/HTTP.txt",
    "https://raw.githubusercontent.com/hookzof/socks5_list/master/proxy.txt",
    "https://free-proxy-list.net/",
    "https://www.sslproxies.org/",
    "https://www.us-proxy.org/",
    "https://www.socks-proxy.net/",
]

async def fetch_source(session, url, result_set):
    try:
        timeout = aiohttp.ClientTimeout(total=4)
        async with session.get(url, timeout=timeout, ssl=False,
                               headers={"User-Agent": "Mozilla/5.0"}) as resp:
            if resp.status != 200:
                return
            text = await resp.text(errors='ignore')
            if '<html' in text.lower() or '<body' in text.lower():
                matches = re.findall(r'\b(?:\d{1,3}\.){3}\d{1,3}:\d+\b', text)
                for m in matches:
                    result_set.add(m)
            else:
                if text.strip().startswith('{') or text.strip().startswith('['):
                    try:
                        data = json.loads(text)
                        if isinstance(data, list):
                            for item in data:
                                if isinstance(item, str):
                                    result_set.add(item)
                        elif isinstance(data, dict):
                            for key in ['proxy', 'proxies', 'data']:
                                if key in data:
                                    if isinstance(data[key], str):
                                        result_set.add(data[key])
                                    elif isinstance(data[key], list):
                                        for x in data[key]:
                                            if isinstance(x, str):
                                                result_set.add(x)
                    except:
                        pass
                else:
                    for line in text.split('\n'):
                        line = line.strip()
                        if ':' in line:
                            result_set.add(line)
    except:
        pass

async def test_single_proxy(session, proxy):
    try:
        timeout = aiohttp.ClientTimeout(total=3)
        connector = aiohttp.TCPConnector(ssl=False)
        async with session.get(
            "https://api.telegram.org",
            proxy=f"http://{proxy}",
            timeout=timeout,
            connector=connector
        ) as resp:
            return resp.status < 500
    except:
        return False

async def fetch_and_test_proxies():
    global active_proxy
    print("🔍 Fetching live proxies...")
    raw_proxies = set()
    async with aiohttp.ClientSession() as session:
        tasks = [fetch_source(session, url, raw_proxies) for url in PROXY_SOURCES]
        await asyncio.gather(*tasks, return_exceptions=True)

    valid = []
    for p in raw_proxies:
        p = p.strip()
        match = re.match(r'^(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}):(\d+)$', p)
        if match:
            valid.append(f"{match.group(1)}:{match.group(2)}")
    valid = list(set(valid))
    print(f"📦 Total unique proxies: {len(valid)}")

    if not valid:
        return None

    working = []
    async with aiohttp.ClientSession() as session:
        chunk = valid[:100]
        results = await asyncio.gather(*[test_single_proxy(session, p) for p in chunk], return_exceptions=True)
        working = [p for p, ok in zip(chunk, results) if ok is True]

    if working:
        active_proxy = random.choice(working)
        print(f"✅ Working proxy: {active_proxy}")
        return active_proxy
    print("❌ No working proxy found, connecting direct...")
    return None

# ================= TELETHON BOT LOGIC =================
async def fetch_bot_data(full_command, target_chat):
    try:
        if not client.is_connected():
            await client.connect()

        await client.send_message(target_chat, full_command)
        result_text = None
        start_time = time.time()

        @client.on(events.NewMessage(chats=target_chat))
        async def handler(event):
            nonlocal result_text
            if result_text:
                return
            if event.message.out:
                return
            text = event.message.text or ""
            if "{" in text and "}" in text:
                result_text = text
            elif "SUCCESS" in text or "Details" in text or "ᴛᴇʟᴇɢraᴍ ɪᴅ" in text:
                result_text = text

        while time.time() - start_time < 25:
            if result_text:
                break
            await asyncio.sleep(1)

        client.remove_event_handler(handler)

        if result_text:
            json_match = re.search(r'\{.*\}', result_text, re.DOTALL)
            if json_match:
                return json_match.group(0)
            return result_text
        return "Timeout: Bot ne reply nahi diya."
    except Exception as e:
        return f"Error: {str(e)}"

# ================= HTML HOMEPAGE =================
HOMEPAGE = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>OSINT API - Command Center</title>
<style>
*{margin:0;padding:0;box-sizing:border-box;font-family:'Segoe UI',Tahoma,sans-serif}
body{background:linear-gradient(135deg,#0f172a 0%,#1e293b 100%);color:#e2e8f0;min-height:100vh;padding:20px}
.container{max-width:1100px;margin:0 auto}
header{text-align:center;padding:40px 20px 30px;border-bottom:1px solid #334155;margin-bottom:30px}
header h1{font-size:2.5rem;background:linear-gradient(90deg,#38bdf8,#818cf8,#c084fc);-webkit-background-clip:text;-webkit-text-fill-color:transparent;margin-bottom:10px}
header p{color:#94a3b8;font-size:1rem}
.status{display:inline-block;margin-top:15px;padding:6px 16px;border-radius:20px;background:#064e3b;color:#6ee7b7;font-size:0.85rem;border:1px solid #10b981}
h2{color:#38bdf8;margin:30px 0 15px;font-size:1.4rem;border-left:4px solid #38bdf8;padding-left:12px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:15px}
.card{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:18px;transition:all 0.3s;cursor:pointer}
.card:hover{border-color:#38bdf8;transform:translateY(-3px);box-shadow:0 8px 20px rgba(56,189,248,0.15)}
.card h3{color:#f1f5f9;font-size:1rem;margin-bottom:8px}
.card .endpoint{color:#94a3b8;font-size:0.8rem;word-break:break-all;font-family:'Courier New',monospace;background:#0f172a;padding:6px 8px;border-radius:5px;margin-bottom:8px}
.card .example{color:#6ee7b7;font-size:0.78rem;font-family:'Courier New',monospace;background:#064e3b;padding:8px 10px;border-radius:5px;overflow-x:auto;white-space:pre;line-height:1.5}
.tag{display:inline-block;font-size:0.7rem;padding:2px 8px;border-radius:10px;background:#3730a3;color:#c7d2fe;margin-bottom:6px}
footer{text-align:center;padding:30px 0;color:#64748b;font-size:0.85rem;border-top:1px solid #334155;margin-top:40px}
a{color:#38bdf8;text-decoration:none}
.note{background:#422006;border:1px solid #f59e0b;color:#fbbf24;padding:12px 16px;border-radius:8px;margin:15px 0;font-size:0.85rem}
</style>
</head>
<body>
<div class="container">
<header>
<h1>🔍 OSINT API Command Center</h1>
<p>All-in-one Telegram-based OSINT lookup API</p>
<div class="status">● API Online</div>
</header>

<div class="note">
💡 <b>Tip:</b> Use <code>/group&amp;command=value</code> for Group bot, or <code>/command=value</code> for default Bot.
</div>

<h2>📋 Available Endpoints</h2>
<div class="grid" id="endpoints"></div>

<footer>
<p>Base URL: <code id="baseurl"></code></p>
<p style="margin-top:8px">Powered by Flask + Telethon + Python Asyncio</p>
</footer>
</div>

<script>
document.getElementById('baseurl').textContent = window.location.origin;
const endpoints = [
{tag:"Phone",title:"Number to Info",route:"/num=<phone>",example:"/num=9093614290"},
{tag:"Phone",title:"Phone Info",route:"/phoneinfo=<phone>",example:"/phoneinfo=9093614290"},
{tag:"Gas",title:"HP Gas Info",route:"/hp=<phone>",example:"/hp=7074578844"},
{tag:"Aadhaar",title:"Aadhaar to Family",route:"/family=<aadhaar>",example:"/family=672459048432"},
{tag:"Aadhaar",title:"Aadhaar Details",route:"/aadhar=<aadhaar>",example:"/aadhar=672459048432"},
{tag:"Aadhaar",title:"Aadhaar to Ration",route:"/a2r=<aadhaar>",example:"/a2r=512798565716"},
{tag:"Ration",title:"Ration Card Info",route:"/ration=<ration>",example:"/ration=512798565716"},
{tag:"UPI",title:"UPI Details",route:"/upi=<upi_id>",example:"/upi=9593964430@ibl"},
{tag:"UPI",title:"Number to UPI",route:"/numtoupi=<phone>",example:"/numtoupi=9123672075"},
{tag:"PAN",title:"PAN Details",route:"/pan=<pan>",example:"/pan=CFXPV5799D"},
{tag:"PAN",title:"PAN Details 2",route:"/pan2=<pan>",example:"/pan2=BBGPP5787F"},
{tag:"PAN",title:"PAN Search",route:"/pathpan=<pan>",example:"/pathpan=CFXPV5799D"},
{tag:"Vehicle",title:"Vehicle RC Info",route:"/rc=<rc>",example:"/rc=WB26AW3880"},
{tag:"Vehicle",title:"Vehicle RC Info 2",route:"/rc2=<rc>",example:"/rc2=25BH2543H"},
{tag:"Vehicle",title:"Vehicle to Number",route:"/v2n=<rc>",example:"/v2n=MH47CD9112"},
{tag:"Telegram",title:"Telegram Info",route:"/tg=<username>",example:"/tg=8269316828"},
{tag:"All-in-One",title:"All-in-One Search",route:"/all=<number>",example:"/all=9093614290"}
];

const grid = document.getElementById('endpoints');
endpoints.forEach(e => {
  const card = document.createElement('div');
  card.className = 'card';
  card.innerHTML = `
    <div class="tag">${e.tag}</div>
    <h3>${e.title}</h3>
    <div class="endpoint">${e.route}</div>
    <div class="example">GET ${e.example}</div>
  `;
  card.onclick = () => {
    navigator.clipboard.writeText(window.location.origin + e.example);
    card.style.borderColor = '#10b981';
    setTimeout(()=>card.style.borderColor='', 600);
  };
  grid.appendChild(card);
});
</script>
</body>
</html>
"""

# ================= FLASK ROUTES =================
@app.route('/')
def home():
    return render_template_string(HOMEPAGE)

@app.route('/tg=<path:target>')
def telegram_lookup(target):
    if not target:
        return jsonify({"error": "No username or ID provided"}), 400
    if not target.startswith('@') and not target.isdigit():
        target = '@' + target

    if telethon_loop is None or not telethon_loop.is_running():
        return jsonify({"error": "Telethon client not connected properly"}), 500

    target_chat = BOT_USERNAME
    full_command = target

    future = asyncio.run_coroutine_threadsafe(fetch_bot_data(full_command, target_chat), telethon_loop)
    try:
        result_text = future.result(timeout=35)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

    if "Error" in result_text or "Timeout" in result_text:
        return jsonify({"error": result_text}), 400

    return jsonify({"target": target, "reply": result_text})


@app.route('/<path:full_path>')
def dynamic_command(full_path):
    valid_commands = [
        'num', 'phoneinfo', 'hp', 'family', 'aadhar', 'a2r',
        'ration', 'upi', 'numtoupi', 'pan', 'pan2', 'pathpan',
        'rc', 'rc2', 'v2n', 'tg', 'all'
    ]

    target_chat = BOT_USERNAME
    command_path = full_path

    if full_path.startswith("group&"):
        target_chat = GROUP_ID
        command_path = full_path.replace("group&", "", 1)
    elif full_path.startswith("bot&"):
        target_chat = BOT_USERNAME
        command_path = full_path.replace("bot&", "", 1)

    if "=" not in command_path:
        return jsonify({"error": "Invalid format. Use '/command=value' or '/group&command=value'"}), 400

    command, value = command_path.split("=", 1)

    if command not in valid_commands:
        return jsonify({"error": f"Invalid command '{command}'", "available": valid_commands}), 400

    if telethon_loop is None or not telethon_loop.is_running():
        return jsonify({"error": "Telethon client not connected properly"}), 500

    full_command = f"/{command} {value}"

    future = asyncio.run_coroutine_threadsafe(fetch_bot_data(full_command, target_chat), telethon_loop)
    try:
        result_data = future.result(timeout=35)
    except TimeoutError:
        return jsonify({"error": "Request Timeout."}), 504
    except Exception as e:
        return jsonify({"error": str(e)}), 500

    if "Error" in result_data or "Timeout" in result_data:
        return jsonify({"error": result_data}), 400

    try:
        parsed_json = json.loads(result_data)
        return jsonify({
            "command": full_command,
            "target": "Group" if target_chat == GROUP_ID else "Bot",
            "status": "success",
            "data": parsed_json
        })
    except:
        return jsonify({
            "command": full_command,
            "target": "Group" if target_chat == GROUP_ID else "Bot",
            "status": "success",
            "data": result_data
        })


@app.route('/health')
def health():
    return jsonify({
        "status": "ok",
        "telethon_connected": telethon_loop is not None and telethon_loop.is_running(),
        "active_proxy": active_proxy
    })

# ================= TELETHON THREAD =================
def start_telethon():
    global telethon_loop, client
    telethon_loop = asyncio.new_event_loop()
    asyncio.set_event_loop(telethon_loop)

    proxy_str = telethon_loop.run_until_complete(fetch_and_test_proxies())

    if proxy_str:
        from python_socks.async_.asyncio import Proxy
        from functools import partial
        host, port = proxy_str.split(':')

        async def connector(ip, tport):
            proxy = Proxy.from_url(f"http://{host}:{port}")
            sock = await proxy.connect(dest_host=ip, dest_port=tport)
            return await asyncio.open_connection(sock=sock)

        client = TelegramClient(
            StringSession(SESSION_STRING), API_ID, API_HASH,
            connection=None,
            auto_reconnect=True
        )
        original_connect = client.connect
        print(f"🔗 Using proxy: {proxy_str}")
    else:
        print("⚠️ No proxy, connecting directly...")
        client = TelegramClient(StringSession(SESSION_STRING), API_ID, API_HASH)

    try:
        print("Telethon connecting...")
        telethon_loop.run_until_complete(client.connect())
        if not telethon_loop.run_until_complete(client.is_user_authorized()):
            print("ERROR: Session invalid!")
            return
        print("✅ Telethon Connected!")
        telethon_loop.run_forever()
    except Exception as e:
        print(f"Telethon Start Error: {e}")


if __name__ == '__main__':
    port = int(os.environ.get("PORT", 5000))
    t = threading.Thread(target=start_telethon, daemon=True)
    t.start()
    time.sleep(8)
    print(f"🚀 Flask running on port {port}")
    app.run(host='0.0.0.0', port=port, debug=False, use_reloader=False)
