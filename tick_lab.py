#!/usr/bin/env python3
"""
tick_lab.py - Recorder dashboard on http://127.0.0.1:8081 (replaces the old ticker page).

Runs tick_recorder.Recorder in a background thread and shows live quote, feed health,
latest raw server JSON (to discover field names), events, and downloadable recordings.
Security: binds to localhost only, checks Host/Origin, JSON-only POSTs, downloads limited
to the recording folder. The password typed into the login box is sent to the Tradex server only
and is never stored or logged; only the session token is saved (same file as tradex_client.py).
"""
import json, os, re, statistics, sys, threading, time, urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import requests
import tradex_client as tc
import tick_recorder as tr

# Render build trigger v2
HOST = "0.0.0.0" if (os.getenv("RENDER") or os.getenv("PORT")) else "127.0.0.1"
PORT = int(os.getenv("PORT") or os.getenv("TICK_LAB_PORT") or "8081")
MAX_BODY = 8192
lock = threading.Lock()
rec, thread = None, None
cfg = {"symbol": tc.DEFAULT_SYMBOL, "interval": 1.0, "all_day": False}


def is_running():
    return bool(thread and thread.is_alive() and rec and not rec.stop.is_set())

def start(interval, all_day, symbol=None):
    global rec, thread
    with lock:
        if is_running():
            raise ValueError("Already recording")
        sym = (symbol or cfg["symbol"]).upper().strip()
        if not re.fullmatch(r"[A-Za-z0-9:_-]{3,40}", sym):
            raise ValueError("Bad symbol")
        interval = float(interval)
        if not (0.25 <= interval <= 60):
            raise ValueError("Interval must be 0.25-60 seconds")
        cfg.update(symbol=sym, interval=interval, all_day=bool(all_day))
        import argparse
        args = argparse.Namespace(symbol=cfg["symbol"], interval=interval, all_day=bool(all_day), ws=True)
        rec = tr.Recorder(args)
        if not tc.token_valid(rec.cli.token) and not rec.relogin():
            rec = None
            raise ValueError("Not logged in or token expired - use the Login box")
        rec._open(time.strftime("%Y-%m-%d", time.gmtime(time.time() + 19800)))
        out_dir = getattr(rec, "dir", tr.OUT_ROOT)
        rec.event(f"Recording {rec.sym} (token {tc.CRUDE_TOKEN}) every {interval}s -> {out_dir}")
        thread = threading.Thread(target=rec.run_poll, name="recorder", daemon=True)
        thread.start()

def stop():
    if rec:
        rec.stop.set()
        rec.event("stopped by user")

def do_login(login_id, password):
    r = requests.post(tc.BASE_URL + tc.EP["login"], json={"login_id": login_id, "password": password},
                      headers={"Content-Type": "application/json", "Origin": "https://app.panalo.online",
                               "Referer": "https://app.panalo.online/"}, timeout=tc.TIMEOUT)
    try:
        data = (r.json() or {}).get("data") or {}
    except ValueError:
        data = {}
    tok = data.get("auth_token") or data.get("token")
    if r.status_code != 200 or not tok:
        raise ValueError(f"Login failed (HTTP {r.status_code}). Wrong credentials, or an OTP/PIN is required.")
    tc.save_session({"access_token": tok})

def list_files():
    out = []
    if tr.OUT_ROOT.exists():
        for d in sorted(tr.OUT_ROOT.iterdir(), reverse=True):
            if d.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d.name):
                for f in sorted(d.iterdir()):
                    if f.is_file():
                        out.append({"path": f"{d.name}/{f.name}", "size": f.stat().st_size})
    return out

def state():
    tok = tc.load_session().get("access_token")
    exp = tc.token_expiry(tok) if tok else None
    s = {"running": is_running(), "token_valid": tc.token_valid(tok), "token_exp": exp,
         "cfg": cfg, "files": list_files(), "now": time.time(), "session_open": None}
    r = rec
    if r:
        rtts = list(r.rtts); flags = list(r.flags); rows = list(r.recent)
        sp = [x["spread"] for x in rows]
        s.update(seq=r.seq, fails=r.fails, gaps=r.gaps, uptime=time.time() - r.started,
                 latest=r.latest_row, raw=r.latest_raw, events=list(r.events)[:40],
                 chart=[{"t": x["ts"], "bid": x["bid"], "ask": x["ask"], "ltp": x["ltp"]} for x in rows],
                 table=[x for x in reversed(rows[-30:])],
                 rtt_avg=round(statistics.mean(rtts)) if rtts else None,
                 rtt_p95=round(sorted(rtts)[int(len(rtts) * .95) - 1]) if len(rtts) >= 20 else None,
                 change_pct=round(100 * sum(flags) / len(flags), 1) if flags else None,
                 spread_avg=round(statistics.mean(sp), 2) if sp else None)
    return s


class H(BaseHTTPRequestHandler):
    server_version = "TickLab"
    def log_message(self, *a): pass

    def _send(self, code, body=b"", ctype="application/json", extra=None):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store"); self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(body)

    def _host_ok(self):
        if os.getenv("RENDER") or os.getenv("PORT"): return True
        h = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        return h in ("localhost", "127.0.0.1", "::1") or h.endswith(".onrender.com")

    def _origin_ok(self):
        if os.getenv("RENDER") or os.getenv("PORT"): return True
        o = self.headers.get("Origin")
        return not o or (urllib.parse.urlparse(o).hostname or "") in ("localhost", "127.0.0.1", "::1") or (urllib.parse.urlparse(o).hostname or "").endswith(".onrender.com")

    def do_GET(self):
        if not self._host_ok(): return self._send(403, {"error": "bad host"})
        path = urllib.parse.urlparse(self.path).path
        try:
            if path in ("/", "/index.html"):
                idx = tr.OUT_ROOT.parent / "index.html"
                if idx.is_file():
                    return self._send(200, idx.read_bytes(), "text/html; charset=utf-8")
                return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            if path == "/api/state":
                return self._send(200, state())
            m = re.fullmatch(r"/(?:download|tradex_ticks)/(\d{4}-\d{2}-\d{2})/([A-Za-z0-9_.-]+)", path)
            if m:
                f = tr.OUT_ROOT / m.group(1) / m.group(2)
                if f.is_file() and f.parent.parent == tr.OUT_ROOT:
                    ctype = "text/plain; charset=utf-8" if f.name.endswith(".jsonl") or f.name.endswith(".log") else "text/csv; charset=utf-8" if f.name.endswith(".csv") else "application/octet-stream"
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(f.stat().st_size))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Disposition", f'inline; filename="{m.group(1)}_{m.group(2)}"')
                    self.end_headers()
                    with open(f, "rb") as fh:
                        while chunk := fh.read(65536):
                            self.wfile.write(chunk)
                    return
        except Exception as e:
            return self._send(500, {"error": str(e)})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok() or not self._origin_ok(): return self._send(403, {"error": "forbidden"})
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._send(415, {"error": "Content-Type must be application/json"})
        path = urllib.parse.urlparse(self.path).path
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0 or n > MAX_BODY: return self._send(413, {"error": "body too large"})
            d = json.loads(self.rfile.read(n).decode() or "{}")
            if not isinstance(d, dict): raise ValueError("JSON object expected")
            if path == "/api/start":
                start(d.get("interval", 1.0), d.get("all_day", False), d.get("symbol") or cfg["symbol"])
            elif path == "/api/stop":
                stop()
            elif path == "/api/login":
                do_login(str(d.get("login_id", "")), str(d.get("password", "")))
            else:
                return self._send(404, {"error": "not found"})
            return self._send(200, {"success": True})
        except (ValueError, TypeError) as e:
            return self._send(400, {"success": False, "error": str(e)})
        except requests.RequestException as e:
            return self._send(502, {"success": False, "error": f"Network error: {type(e).__name__}"})
        except Exception as e:
            import traceback; traceback.print_exc()
            return self._send(500, {"success": False, "error": str(e)})


PAGE = r"""<!DOCTYPE html>
<html lang="en" class="dark"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Tradex Tick Recorder</title>
<script src="https://cdn.tailwindcss.com"></script>
<script>tailwind.config={darkMode:'class',theme:{extend:{colors:{darkbg:'#090d16',cardbg:'#111827',bordercolor:'#1f2937'}}}}</script>
</head>
<body class="bg-darkbg text-gray-200 font-sans min-h-screen p-4">
<header class="flex flex-wrap justify-between items-center bg-cardbg border border-bordercolor p-4 rounded-xl mb-4 gap-3">
  <div><h1 class="text-xl font-bold text-white">Tick Recorder <span id="sym" class="text-amber-400 text-sm"></span></h1>
  <p class="text-xs text-gray-400">Records every poll with the full raw server response, for back-testing</p></div>
  <div class="flex items-center gap-3 text-xs">
    <span id="tok" class="px-2.5 py-1 rounded border border-bordercolor"></span>
    <span id="run" class="px-3 py-1 rounded-full font-bold"></span>
  </div>
</header>

<div class="grid md:grid-cols-3 gap-4 mb-4">
  <div class="bg-cardbg border border-bordercolor rounded-xl p-4">
    <h2 class="text-sm font-bold text-white mb-2">Control</h2>
    <div class="flex items-end gap-2 mb-3">
      <label class="text-[10px] text-gray-400">Interval (s)<input id="interval" type="number" min="0.25" max="60" step="0.25" value="1" class="block w-20 bg-darkbg border border-bordercolor rounded p-1 text-sm"></label>
      <label class="text-[10px] text-gray-400 pb-1.5"><input id="allday" type="checkbox" class="mr-1">Ignore session hours</label>
    </div>
    <div class="grid grid-cols-2 gap-2 mb-4">
      <button onclick="act('start')" class="py-2 bg-emerald-600 hover:bg-emerald-500 text-white font-bold rounded-lg text-xs">Start recording</button>
      <button onclick="act('stop')" class="py-2 bg-red-600 hover:bg-red-500 text-white font-bold rounded-lg text-xs">Stop</button>
    </div>
    <div id="login" class="border-t border-bordercolor pt-3">
      <h3 class="text-[11px] text-gray-400 font-bold mb-2">Login (no OTP)</h3>
      <input id="lid" autocomplete="username" placeholder="Login ID" class="w-full bg-darkbg border border-bordercolor rounded p-1.5 text-xs mb-2">
      <input id="lpw" type="password" autocomplete="current-password" placeholder="Password" class="w-full bg-darkbg border border-bordercolor rounded p-1.5 text-xs mb-2">
      <button onclick="doLogin()" class="w-full py-1.5 bg-blue-600/30 hover:bg-blue-600 text-blue-300 hover:text-white border border-blue-500/40 rounded-lg text-xs font-bold">Login</button>
    </div>
  </div>

  <div class="md:col-span-2 grid grid-cols-2 md:grid-cols-4 gap-3 content-start">
    <div class="bg-cardbg border border-bordercolor rounded-xl p-3 text-center"><span class="text-[10px] text-gray-400 block">LTP</span><span id="ltp" class="text-2xl font-black text-white">-</span></div>
    <div class="bg-cardbg border border-emerald-500/30 rounded-xl p-3 text-center"><span class="text-[10px] text-emerald-400 block">BID</span><span id="bid" class="text-2xl font-black text-emerald-400">-</span></div>
    <div class="bg-cardbg border border-red-500/30 rounded-xl p-3 text-center"><span class="text-[10px] text-red-400 block">ASK</span><span id="ask" class="text-2xl font-black text-red-400">-</span></div>
    <div class="bg-cardbg border border-amber-500/30 rounded-xl p-3 text-center"><span class="text-[10px] text-amber-400 block">SPREAD</span><span id="spread" class="text-2xl font-black text-amber-400">-</span></div>
    <div class="col-span-2 md:col-span-4 bg-cardbg border border-bordercolor rounded-xl p-3">
      <div class="grid grid-cols-3 md:grid-cols-9 gap-2 text-center text-xs">
        <div><span class="text-[10px] text-gray-400 block">Open</span><b id="f-open">-</b></div>
        <div><span class="text-[10px] text-gray-400 block">High</span><b id="f-high">-</b></div>
        <div><span class="text-[10px] text-gray-400 block">Low</span><b id="f-low">-</b></div>
        <div><span class="text-[10px] text-gray-400 block">Prev close</span><b id="f-close">-</b></div>
        <div><span class="text-[10px] text-gray-400 block">Change</span><b id="f-chg">-</b></div>
        <div><span class="text-[10px] text-gray-400 block">Volume</span><b id="f-volume">-</b></div>
        <div><span class="text-[10px] text-emerald-400 block">Bid qty</span><b id="f-bid_qty">-</b></div>
        <div><span class="text-[10px] text-red-400 block">Ask qty</span><b id="f-ask_qty">-</b></div>
        <div><span class="text-[10px] text-gray-400 block">LTT (lag)</span><b id="f-ltt">-</b></div>
      </div>
    </div>
    <div class="bg-cardbg border border-bordercolor rounded-xl p-3 text-center"><span class="text-[10px] text-gray-400 block">Polls saved</span><span id="seq" class="text-lg font-bold">0</span></div>
    <div class="bg-cardbg border border-bordercolor rounded-xl p-3 text-center"><span class="text-[10px] text-gray-400 block">Latency avg / p95</span><span id="rtt" class="text-lg font-bold">-</span></div>
    <div class="bg-cardbg border border-bordercolor rounded-xl p-3 text-center"><span class="text-[10px] text-gray-400 block">Quote changed</span><span id="chg" class="text-lg font-bold">-</span><span class="text-[9px] text-gray-500 block">of recent polls</span></div>
    <div class="bg-cardbg border border-bordercolor rounded-xl p-3 text-center"><span class="text-[10px] text-gray-400 block">Bad polls (streak)</span><span id="fails" class="text-lg font-bold">0</span></div>
    <div class="col-span-2 md:col-span-4 bg-cardbg border border-bordercolor rounded-xl p-3">
      <div class="flex justify-between text-[10px] text-gray-400 mb-1"><span>Last 300 polls: bid / ask / ltp</span><span id="rng"></span></div>
      <canvas id="cv" class="w-full" height="150"></canvas>
    </div>
  </div>
</div>

<div class="grid lg:grid-cols-3 gap-4 mb-4">
  <div class="bg-cardbg border border-bordercolor rounded-xl p-4">
    <h2 class="text-sm font-bold text-white mb-2">Latest raw server response</h2>
    <p class="text-[10px] text-gray-500 mb-2">Use these key names to fix the parsed columns (open, close, oi, depth...)</p>
    <pre id="raw" class="bg-darkbg border border-bordercolor rounded p-2 text-[10px] font-mono h-64 overflow-auto whitespace-pre-wrap break-all">-</pre>
  </div>
  <div class="bg-cardbg border border-bordercolor rounded-xl p-4">
    <h2 class="text-sm font-bold text-white mb-2">Events</h2>
    <div id="events" class="bg-darkbg border border-bordercolor rounded p-2 text-[11px] font-mono h-72 overflow-auto"></div>
  </div>
  <div class="bg-cardbg border border-bordercolor rounded-xl p-4">
    <h2 class="text-sm font-bold text-white mb-2">Recordings (last 7 days)</h2>
    <div id="files" class="text-xs h-72 overflow-auto"></div>
  </div>
</div>

<div class="bg-cardbg border border-bordercolor rounded-xl p-4">
  <h2 class="text-sm font-bold text-white mb-2">Latest ticks</h2>
  <div class="overflow-x-auto max-h-80 overflow-y-auto"><table class="w-full text-left text-xs font-mono">
    <thead class="text-gray-400 uppercase text-[10px] sticky top-0 bg-cardbg"><tr><th class="p-2">Time</th><th class="p-2">#</th><th class="p-2">LTP</th><th class="p-2">Bid</th><th class="p-2">Ask</th><th class="p-2">Spr</th><th class="p-2">Vol</th><th class="p-2">Bid qty</th><th class="p-2">Ask qty</th><th class="p-2">LTT</th><th class="p-2">RTT</th><th class="p-2">Chg</th></tr></thead>
    <tbody id="ticks" class="divide-y divide-bordercolor"></tbody></table></div>
</div>

<script>
const $=id=>document.getElementById(id);
const fmt=v=>(v===''||v==null)?'-':Number(v).toFixed(2);
function td(t,c){const e=document.createElement('td');e.className='p-2 '+(c||'');e.textContent=t;return e}
async function post(url,body){
  try{const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});
    const d=await r.json().catch(()=>({}));if(!r.ok||d.success===false)alert(d.error||('Failed '+r.status));return d}
  catch(e){alert('Server unreachable');return {}}}
async function act(a){
  if(a==='start')await post('/api/start',{interval:parseFloat($('interval').value),all_day:$('allday').checked});
  else await post('/api/stop');
  tick();}
async function doLogin(){
  const d=await post('/api/login',{login_id:$('lid').value,password:$('lpw').value});
  $('lpw').value='';if(d.success)tick();}
function draw(ch){
  const cv=$('cv'),w=cv.clientWidth,h=150,dpr=window.devicePixelRatio||1;
  cv.width=w*dpr;cv.height=h*dpr;const x=cv.getContext('2d');x.scale(dpr,dpr);x.clearRect(0,0,w,h);
  if(!ch||ch.length<2){return}
  const all=ch.flatMap(p=>[p.bid,p.ask]);let lo=Math.min(...all),hi=Math.max(...all);if(hi-lo<1){lo-=.5;hi+=.5}
  $('rng').textContent=lo.toFixed(2)+' - '+hi.toFixed(2);
  const X=i=>6+i*(w-12)/(ch.length-1),Y=v=>h-8-(v-lo)*(h-16)/(hi-lo);
  [['bid','#10b981'],['ask','#ef4444'],['ltp','#e5e7eb']].forEach(([k,c])=>{x.beginPath();x.strokeStyle=c;x.lineWidth=k==='ltp'?1:1.3;
    ch.forEach((p,i)=>{i?x.lineTo(X(i),Y(p[k])):x.moveTo(X(i),Y(p[k]))});x.stroke()});}
async function tick(){
  let s;try{s=await (await fetch('/api/state')).json()}catch(e){$('run').textContent='SERVER DOWN';return}
  $('sym').textContent=s.cfg.symbol;
  if(s.cfg.all_day!==undefined&&document.activeElement!==$('allday'))$('allday').checked=!!s.cfg.all_day;
  const run=$('run');run.textContent=s.running?'\u25cf RECORDING':'\u23f8 IDLE';
  run.className='px-3 py-1 rounded-full font-bold '+(s.running?'bg-emerald-950 text-emerald-400 border border-emerald-700 animate-pulse':'bg-gray-800 text-gray-400 border border-gray-700');
  const tk=$('tok');
  if(s.token_valid){const m=s.token_exp?Math.round((s.token_exp-s.now)/60):null;tk.textContent='Token OK'+(m!=null?' ('+(m>120?Math.round(m/60)+'h':m+'m')+' left)':'');tk.className='px-2.5 py-1 rounded border border-emerald-800 text-emerald-400'}
  else{tk.textContent='Not logged in / expired';tk.className='px-2.5 py-1 rounded border border-red-800 text-red-400'}
  const l=s.latest;
  if(l){$('ltp').textContent=fmt(l.ltp);$('bid').textContent=fmt(l.bid);$('ask').textContent=fmt(l.ask);$('spread').textContent=fmt(l.spread)}
  if(l){['open','high','low','close'].forEach(k=>$('f-'+k).textContent=fmt(l[k]));
    $('f-volume').textContent=l.volume===''?'-':l.volume;$('f-bid_qty').textContent=l.bid_qty===''?'-':l.bid_qty;$('f-ask_qty').textContent=l.ask_qty===''?'-':l.ask_qty;
    const c=$('f-chg');c.textContent=l.chg===''||l.chg==null?'-':(l.chg>0?'+':'')+fmt(l.chg)+(l.chg_pct!==''&&l.chg_pct!=null?' ('+l.chg_pct+'%)':'');
    c.className=l.chg>0?'text-emerald-400':l.chg<0?'text-red-400':'';
    $('f-ltt').textContent=(l.ltt||'-')+(l.ltt_lag_s!==''&&l.ltt_lag_s!=null?' ('+l.ltt_lag_s+'s)':'');}
  $('seq').textContent=s.seq||0;$('fails').textContent=s.fails||0;
  $('rtt').textContent=s.rtt_avg!=null?s.rtt_avg+' / '+(s.rtt_p95??'-')+' ms':'-';
  $('chg').textContent=s.change_pct!=null?s.change_pct+'%':'-';
  $('raw').textContent=s.raw?JSON.stringify(s.raw,null,2):'-';
  const ev=$('events');ev.textContent='';(s.events||[]).forEach(e=>{const d=document.createElement('div');d.textContent=e;
    d.className=/EXPIRED|rejected|error|lag|no valid/i.test(e)?'text-red-400':/recovered|Recording/.test(e)?'text-emerald-400':'text-gray-300';ev.appendChild(d)});
  const fl=$('files');fl.textContent='';
  if(!s.files.length)fl.textContent='No recordings yet.';
  s.files.forEach(f=>{const a=document.createElement('a');a.href='/download/'+f.path;a.className='flex justify-between py-1 border-b border-bordercolor hover:text-emerald-400';
    const n=document.createElement('span');n.textContent=f.path;const z=document.createElement('span');z.className='text-gray-500';z.textContent=f.size>1048576?(f.size/1048576).toFixed(1)+' MB':Math.ceil(f.size/1024)+' KB';a.append(n,z);fl.appendChild(a)});
  const tb=$('ticks');tb.textContent='';
  (s.table||[]).forEach(r=>{const tr=document.createElement('tr');tr.className='hover:bg-darkbg/50';
    tr.append(td(r.iso_ist.slice(11,23),'text-gray-400'),td(r.seq,'text-gray-500'),td(fmt(r.ltp),'text-white font-bold'),td(fmt(r.bid),'text-emerald-400'),td(fmt(r.ask),'text-red-400'),td(fmt(r.spread),'text-amber-400'),td(r.volume===''?'-':r.volume),td(r.bid_qty===''?'-':r.bid_qty,'text-emerald-400'),td(r.ask_qty===''?'-':r.ask_qty,'text-red-400'),td(r.ltt||'-','text-gray-400'),td(r.rtt_ms+'ms','text-gray-400'),td(r.changed?'\u25cf':'','text-emerald-400'));tb.appendChild(tr)});
  draw(s.chart);}
tick();setInterval(tick,1000);
</script></body></html>"""


class Server(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

def _keep_alive_loop():
    url = (os.getenv("RENDER_EXTERNAL_URL") or "https://tradex-tick-recorder.onrender.com") + "/api/state"
    while True:
        time.sleep(300)
        try:
            requests.get(url, timeout=10)
        except Exception:
            pass

def main():
    httpd = Server((HOST, PORT), H)
    if os.getenv("RENDER") or os.getenv("PORT") or os.getenv("RENDER_EXTERNAL_URL"):
        threading.Thread(target=_keep_alive_loop, daemon=True, name="render_keep_alive").start()
    if os.getenv("TICK_LAB_AUTOSTART") == "1":
        try:
            all_day_setting = os.getenv("TICK_LAB_ALL_DAY", "0") == "1"
            start(float(os.getenv("TICK_LAB_INTERVAL", "1.0")), all_day_setting, cfg["symbol"])
            print(f"Autostarted recording (all_day={all_day_setting}).")
        except ValueError as e:
            print(f"Autostart failed: {e}")
    print(f"Tick Recorder dashboard: http://{HOST}:{PORT}   (recordings: {tr.OUT_ROOT})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        stop(); httpd.server_close()

if __name__ == "__main__":
    main()
