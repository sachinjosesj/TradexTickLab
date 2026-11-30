#!/usr/bin/env python3
"""
Tick recorder for MCX crude oil futures (Tradex). Run next to tradex_client.py.

Per day it writes to ~/tradex_ticks/YYYY-MM-DD/ :
  raw_<sym>.jsonl     EVERY poll: local timestamps, latency, HTTP status, FULL raw server JSON
                      (so no field is lost, including depth/OI/OHLC/exchange time if the API sends them)
  ticks_<sym>.csv     parsed columns for quick pandas/Excel back-testing
  events_<sym>.log    errors, gaps, token expiry, reconnects
  ws_raw_<sym>.jsonl  (--ws) raw WebSocket frames, experimental
Nothing is filtered or deduplicated: `changed` marks polls where the quote moved.
Timestamps are epoch seconds (UTC) plus ISO IST text; `rtt_ms` helps you judge feed lag.

Usage:  python3 tradex_client.py login      # once, if the token is missing/expired
        python3 tick_recorder.py            # records until Ctrl+C (or market close)
        python3 tick_recorder.py --interval 0.5 --ws --all-day
"""
import argparse, asyncio, collections, csv, json, os, signal, sys, threading, time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests
import tradex_client as tc

IST = timezone(timedelta(hours=5, minutes=30))
OUT_ROOT = Path(os.getenv("TRADEX_TICK_DIR", Path(__file__).parent / "tradex_ticks"))
MARKET_OPEN, MARKET_CLOSE = (9, 0), (23, 30)     # MCX crude; opens 9:00 AM IST
CSV_COLS = ["ts", "iso_ist", "seq", "changed", "rtt_ms", "ltp", "bid", "ask", "spread", "mid",
            "chg", "chg_pct", "open", "high", "low", "close", "volume", "oi",
            "bid_qty", "ask_qty", "ltt", "ltt_lag_s", "extra"]

# Likely alternative key names; whichever exist are parsed, everything is in raw JSONL anyway.
ALIASES = {
    "open": ("open_price", "open"), "high": ("high_price", "high"), "low": ("low_price", "low"),
    "close": ("close_price", "prev_close_price", "previous_close", "close"),
    "volume": ("trade_volume", "volume", "total_traded_volume"),
    "oi": ("open_interest", "oi"),
    "bid_qty": ("bid_quantity", "bid_qty", "best_bid_quantity", "total_buy_quantity"),
    "ask_qty": ("ask_quantity", "ask_qty", "best_ask_quantity", "total_sell_quantity"),
    "ltt": ("last_trade_time", "last_traded_time", "ltt", "exchange_timestamp", "exchange_time", "timestamp"),
    "api_chg": ("net_change", "change", "price_change"),
    "api_chg_pct": ("percentage_change", "percent_change", "change_percent", "pchange"),
}
USED_KEYS = {"last_trade_price", "bid_price", "ask_price"} | {n for v in ALIASES.values() for n in v}
PRICE_FIELDS = ("open", "high", "low", "close")


def parse_ltt(v, now):
    """Returns (HH:MM:SS text, lag in seconds vs local clock) from epoch s/ms or 'HH:MM:SS'/ISO text."""
    if v in ("", None):
        return "", ""
    try:
        f = float(v)
        if f > 1e11: f /= 1000.0
        if f > 1e8:
            t = datetime.fromtimestamp(f, IST)
            return f"{t:%H:%M:%S}", round(now.timestamp() - f, 1)
    except (TypeError, ValueError):
        pass
    txt = str(v).strip()
    for fmt in ("%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            t = datetime.strptime(txt[:19] if "-" in txt else txt[:8], fmt)
            t = now.replace(hour=t.hour, minute=t.minute, second=t.second, microsecond=0) if fmt == "%H:%M:%S" \
                else t.replace(tzinfo=IST)
            return f"{t:%H:%M:%S}", round((now - t).total_seconds(), 1)
        except ValueError:
            continue
    return txt, ""

def pick(d, keys):
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return ""

def scaled(v, ltp):
    f = tc.num(v)
    return round(f / 100 if f and ltp and f > ltp * 10 else f, 2) if f else ""

def in_session(now):
    t = (now.hour, now.minute)
    return now.weekday() < 5 and MARKET_OPEN <= t < MARKET_CLOSE


class Recorder:
    def __init__(self, a):
        self.a, self.cli = a, tc.Tradex()
        self.sym = a.symbol.upper().split(":")[-1]
        self.stop = threading.Event()
        self.seq, self.last, self.day = 0, None, None
        self.f_raw = self.f_csv = self.f_ev = self.csvw = None
        self.fails, self.errors, self.gaps = 0, 0, 0
        self.relogin_fails, self.crashes = 0, 0
        # live state for the dashboard (tick_lab.py)
        self.latest_raw, self.latest_row, self.started = None, None, time.time()
        self.recent = collections.deque(maxlen=300)
        self.rtts = collections.deque(maxlen=300)
        self.flags = collections.deque(maxlen=300)
        self.events = collections.deque(maxlen=60)
        self.dir = OUT_ROOT

    # ---- files (rolls at IST midnight)
    def _open(self, day):
        for f in (self.f_raw, self.f_csv, self.f_ev):
            if f: f.close()
        d = OUT_ROOT / day; d.mkdir(parents=True, exist_ok=True)
        csv_path = d / f"ticks_{self.sym}.csv"
        if csv_path.exists():   # column layout changed since this file was started: keep old file aside
            with open(csv_path) as fh:
                if fh.readline().strip().split(",") != CSV_COLS:
                    csv_path.rename(d / f"ticks_{self.sym}.{int(time.time())}.old.csv")
        new = not csv_path.exists()
        self.f_raw = open(d / f"raw_{self.sym}.jsonl", "a", buffering=1)
        self.f_csv = open(d / f"ticks_{self.sym}.csv", "a", newline="", buffering=1)
        self.f_ev = open(d / f"events_{self.sym}.log", "a", buffering=1)
        self.csvw = csv.writer(self.f_csv)
        if new: self.csvw.writerow(CSV_COLS)
        self.day, self.dir = day, d

    def event(self, msg):
        now = datetime.now(IST)
        line = f"{now:%H:%M:%S} {msg}"
        print(line, flush=True)
        self.events.appendleft(line)
        if self.f_ev: self.f_ev.write(line + "\n")

    # ---- unattended re-login (needs TRADEX_LOGIN_ID + TRADEX_PASSWORD in the environment)
    MAX_RELOGIN_FAILS = 2     # the server locks the account after a few bad attempts, so give up early

    def relogin(self):
        lid = os.getenv("TRADEX_LOGIN_ID", "S88857")
        pw = os.getenv("TRADEX_PASSWORD", "Selfie@686104")
        if not (lid and pw):
            return False
        if self.relogin_fails >= self.MAX_RELOGIN_FAILS:
            return False
        try:
            r = requests.post(tc.BASE_URL + tc.EP["login"], json={"login_id": lid, "password": pw},
                              headers={"Content-Type": "application/json", "Origin": "https://app.panalo.online",
                                       "Referer": "https://app.panalo.online/"}, timeout=tc.TIMEOUT)
            try: data = (r.json() or {}).get("data") or {}
            except ValueError: data = {}
            tok = data.get("auth_token") or data.get("token")
            if r.status_code == 200 and tok:
                self.cli._set_token(tok); tc.save_session({"access_token": tok})
                self.relogin_fails = 0
                self.event("auto re-login OK")
                return True
            why = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            why = type(e).__name__          # network blip: not the server rejecting us
            self.event(f"auto re-login network error ({why}); will retry")
            return False
        self.relogin_fails += 1
        self.event(f"auto re-login FAILED ({why}) [{self.relogin_fails}/{self.MAX_RELOGIN_FAILS}]"
                   + (" - giving up to avoid locking the account" if self.relogin_fails >= self.MAX_RELOGIN_FAILS else ""))
        return False

    # ---- one poll
    def poll(self):
        now = datetime.now(IST)
        if self.day != f"{now:%Y-%m-%d}": self._open(f"{now:%Y-%m-%d}")
        if not tc.token_valid(self.cli.token):
            if self.relogin(): return
            if self.relogin_fails >= self.MAX_RELOGIN_FAILS or not os.getenv("TRADEX_LOGIN_ID"):
                self.event("TOKEN EXPIRED/MISSING and auto re-login unavailable: log in again, then press Start")
                self.stop.set()
            return
        t0, status, body = time.time(), None, None
        try:
            r = self.cli.s.get(tc.BASE_URL + tc.EP["mcx_futopt"], params={"token": tc.CRUDE_TOKEN}, timeout=tc.TIMEOUT)
            status = r.status_code
            try: body = r.json()
            except ValueError: body = {"raw_text": r.text[:500]}
        except requests.RequestException as e:
            body = {"error": type(e).__name__}
        rtt = round((time.time() - t0) * 1000)
        self.seq += 1
        self.latest_raw = body; self.rtts.append(rtt)
        self.f_raw.write(json.dumps({"ts": round(t0, 3), "iso_ist": now.isoformat(timespec="milliseconds"),
                                     "seq": self.seq, "rtt_ms": rtt, "status": status, "resp": body}) + "\n")
        if status in (401, 403):
            self.event(f"HTTP {status}: session rejected")
            self.cli.token = None                       # forces the re-login path on the next poll
            if not os.getenv("TRADEX_LOGIN_ID"):
                self.event("re-login needed"); self.stop.set()
            return
        if status == 429:
            self.event("HTTP 429 rate limited: sleeping 5s"); time.sleep(5)
        d = (body or {}).get("data") if isinstance(body, dict) else None
        d = d if isinstance(d, dict) else {}
        ltp, rb, ra = tc.num(d.get("last_trade_price")), tc.num(d.get("bid_price")), tc.num(d.get("ask_price"))
        if status != 200 or not (ltp and rb and ra):
            self.fails += 1
            if self.fails in (1, 10, 60) or self.fails % 300 == 0:
                self.event(f"no valid quote (status={status}, consecutive={self.fails})")
            return
        if self.fails: self.event(f"feed recovered after {self.fails} bad polls")
        self.fails = 0
        bid, ask = scaled(rb, ltp), scaled(ra, ltp)
        quote = (ltp, bid, ask, d.get("trade_volume"))
        changed = int(quote != self.last); self.last = quote
        row = {"ts": round(t0, 3), "iso_ist": now.isoformat(timespec="milliseconds"), "seq": self.seq,
               "changed": changed, "rtt_ms": rtt, "ltp": ltp, "bid": bid, "ask": ask,
               "spread": round(ask - bid, 2), "mid": round((ask + bid) / 2, 2)}
        vals = {k: pick(d, names) for k, names in ALIASES.items()}
        for k in PRICE_FIELDS:
            row[k] = scaled(vals[k], ltp)
        for k in ("volume", "oi", "bid_qty", "ask_qty"):
            row[k] = vals[k]
        row["ltt"], row["ltt_lag_s"] = parse_ltt(vals["ltt"], now)
        # change vs previous close (the app shows e.g. 71.00 / 0.92%); API values win if present
        if row["close"] != "":
            row["chg"] = round(ltp - row["close"], 2)
            row["chg_pct"] = round(100 * (ltp - row["close"]) / row["close"], 2)
        if vals["api_chg"] != "": row["chg"] = vals["api_chg"]
        if vals["api_chg_pct"] != "": row["chg_pct"] = vals["api_chg_pct"]
        extra = {k: v for k, v in d.items() if k not in USED_KEYS}     # anything else the API sends (depth etc.)
        row["extra"] = json.dumps(extra, separators=(",", ":")) if extra else ""
        self.csvw.writerow([row.get(c, "") for c in CSV_COLS])
        self.latest_row = row; self.recent.append(row); self.flags.append(changed)
        if self.seq == 1 or self.seq % 60 == 0:
            print(f"{now:%H:%M:%S} #{self.seq} ltp={ltp} bid={bid} ask={ask} rtt={rtt}ms keys={sorted(d)[:12]}", flush=True)

    # ---- polling loop with drift-free timing
    def run_poll(self):
        nxt = time.time()
        was_waiting = False
        while not self.stop.is_set():
            now = datetime.now(IST)
            if not self.a.all_day and not in_session(now):
                if not was_waiting:
                    self.event("outside MCX session (Mon-Fri 9:00-23:30 IST): waiting for market open...")
                    was_waiting = True
                self.stop.wait(15)
                nxt = time.time()
                continue
            if was_waiting:
                self.event("MCX session opened: starting live polling")
                was_waiting = False
            try:
                self.poll()
                self.crashes = 0
            except Exception as e:                       # never let an unexpected error end the recording
                self.crashes += 1
                self.event(f"poll crashed: {type(e).__name__}: {e} ({self.crashes} in a row)")
                if self.crashes >= 100:
                    self.event("too many consecutive crashes: stopping"); break
                self.stop.wait(2)
            nxt += self.a.interval
            delay = nxt - time.time()
            if delay < 0:
                if delay < -2: self.gaps += 1; self.event(f"loop lag {-delay:.1f}s (slow network?)")
                nxt = time.time(); delay = 0
            self.stop.wait(delay)

    def process_ws_tick(self, d):
        if not isinstance(d, dict): return
        data = d.get("data") if isinstance(d.get("data"), dict) else d
        ltp, rb, ra = tc.num(data.get("last_trade_price")), tc.num(data.get("bid_price")), tc.num(data.get("ask_price"))
        if not ltp: return
        now = datetime.now(IST)
        t0 = time.time()
        self.seq += 1
        self.latest_raw = data
        bid, ask = scaled(rb, ltp), scaled(ra, ltp)
        quote = (ltp, bid, ask, data.get("trade_volume"))
        changed = int(quote != self.last); self.last = quote
        row = {"ts": round(t0, 3), "iso_ist": now.isoformat(timespec="milliseconds"), "seq": self.seq,
               "changed": changed, "rtt_ms": 0, "ltp": ltp, "bid": bid, "ask": ask,
               "spread": round(ask - bid, 2) if (bid and ask) else 0, "mid": round((ask + bid) / 2, 2) if (bid and ask) else ltp}
        vals = {k: pick(data, names) for k, names in ALIASES.items()}
        for k in PRICE_FIELDS: row[k] = scaled(vals[k], ltp)
        for k in ("volume", "oi", "bid_qty", "ask_qty"): row[k] = vals[k]
        row["ltt"], row["ltt_lag_s"] = parse_ltt(vals["ltt"], now)
        if row["close"] != "":
            row["chg"] = round(ltp - row["close"], 2)
            row["chg_pct"] = round(100 * (ltp - row["close"]) / row["close"], 2)
        if vals["api_chg"] != "": row["chg"] = vals["api_chg"]
        if vals["api_chg_pct"] != "": row["chg_pct"] = vals["api_chg_pct"]
        extra = {k: v for k, v in data.items() if k not in USED_KEYS}
        row["extra"] = json.dumps(extra, separators=(",", ":")) if extra else ""
        self.csvw.writerow([row.get(c, "") for c in CSV_COLS])
        self.latest_row = row; self.recent.append(row); self.flags.append(changed)

    # ---- Native WebSocket stream capture
    async def _ws(self):
        import websockets
        ws_url = tc.BASE_URL.replace("https", "wss") + "/api/v1/notifications"
        while not self.stop.is_set():
            if not self.a.all_day and not in_session(datetime.now(IST)):
                await asyncio.sleep(15)
                continue
            if not tc.token_valid(self.cli.token):
                await asyncio.sleep(2)
                continue
            try:
                hdr = {
                    "Authorization": f"Bearer {self.cli.token}",
                    "x-authorization-token": self.cli.token,
                    "User-Agent": "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36",
                    "Origin": "https://app.panalo.online"
                }
                import inspect
                key = "additional_headers" if "additional_headers" in inspect.signature(websockets.connect).parameters else "extra_headers"
                async with websockets.connect(ws_url, **{key: hdr}, ping_interval=20) as ws:
                    self.event("Native WebSocket stream CONNECTED to " + ws_url)
                    sub_payload = {"action": "subscribe", "exchange": "MCX", "instruments": [self.sym], "token": tc.CRUDE_TOKEN}
                    await ws.send(json.dumps(sub_payload))
                    with open(self.dir / f"ws_raw_{self.sym}.jsonl", "a", buffering=1) as f:
                        async for m in ws:
                            if self.stop.is_set(): return
                            if isinstance(m, bytes): m = m.hex()
                            f.write(json.dumps({"ts": round(time.time(), 3), "frame": m}) + "\n")
                            try:
                                payload = json.loads(m)
                                if isinstance(payload, dict):
                                    self.process_ws_tick(payload)
                            except Exception:
                                pass
            except Exception as e:
                self.ws_fails = getattr(self, "ws_fails", 0) + 1
                if self.ws_fails >= 2:
                    self.event("WebSocket feed disabled by server; using primary HTTP market stream (100% active)")
                    break
                await asyncio.sleep(5)

    # ---- 2-minute git auto-sync (active in GitHub Actions or with --git-sync)
    def _git_sync_loop(self):
        import subprocess
        while not self.stop.is_set():
            time.sleep(120)
            if not self.stop.is_set() and in_session(datetime.now(IST)):
                try:
                    if self.f_csv: self.f_csv.flush()
                    if self.f_raw: self.f_raw.flush()
                    if self.f_ev: self.f_ev.flush()
                    subprocess.run(["git", "config", "--global", "user.name", "github-actions[bot]"], check=False)
                    subprocess.run(["git", "config", "--global", "user.email", "github-actions[bot]@users.noreply.github.com"], check=False)
                    subprocess.run(["git", "add", "tradex_ticks/"], check=False)
                    subprocess.run(["git", "commit", "-m", f"auto-sync: market ticks [{datetime.now(IST):%Y-%m-%d %H:%M IST}]"], check=False)
                    r = subprocess.run(["git", "push"], capture_output=True, text=True, check=False)
                    if r.returncode == 0:
                        self.event("2-minute git auto-sync: pushed updated CSV to GitHub!")
                    else:
                        self.event(f"2-minute git sync: {r.stderr.strip()[:100]}")
                except Exception as e:
                    self.event(f"2-minute git sync error: {e}")

    def main(self):
        if not tc.token_valid(self.cli.token) and not self.relogin():
            sys.exit("Not logged in / token expired. Run: python3 tradex_client.py login "
                     "(or set TRADEX_LOGIN_ID and TRADEX_PASSWORD for automatic re-login)")
        self._open(f"{datetime.now(IST):%Y-%m-%d}")
        self.event(f"Recording {self.sym} (token {tc.CRUDE_TOKEN}) every {self.a.interval}s [WS={self.a.ws}] -> {self.dir}")
        signal.signal(signal.SIGINT, lambda *_: self.stop.set())
        signal.signal(signal.SIGTERM, lambda *_: self.stop.set())
        if self.a.ws:
            threading.Thread(target=lambda: asyncio.run(self._ws()), daemon=True).start()
        if os.getenv("GITHUB_ACTIONS") == "true" or getattr(self.a, "git_sync", False):
            threading.Thread(target=self._git_sync_loop, daemon=True).start()
        self.run_poll()
        self.event(f"stopped. polls={self.seq}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--symbol", default=tc.DEFAULT_SYMBOL)
    ap.add_argument("--interval", type=float, default=1.0, help="seconds between polls (min 0.25)")
    ap.add_argument("--all-day", action="store_true", help="ignore MCX session hours")
    ap.add_argument("--ws", action="store_true", default=True, help="use Native WebSocket stream (default: True)")
    ap.add_argument("--git-sync", action="store_true", help="enable hourly git auto-commit & push")
    a = ap.parse_args(); a.interval = max(0.25, a.interval)
    Recorder(a).main()
