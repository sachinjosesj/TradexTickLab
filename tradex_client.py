#!/usr/bin/env python3
"""
Tradex client - login_id/password login (no OTP) + guarded MCX crude oil futures orders.
Built from the project's auth.py / order_manager.py / paper_engine.py.

VERIFIED by your code: login path + fields, token location, auth headers, MCX quote shape.
NOT VERIFIED: the live-order endpoint and its field names (see FIELDS / EP["cover"]).

Safety: DRY-RUN unless --live AND typing "yes"; crude futures only; 1-lot cap;
mandatory stop-loss on the correct side of a FRESH live quote; min gap between orders.
Credentials come from env/prompt only; never hard-code them.
"""
import argparse, base64, getpass, json, logging, os, sys, time
from pathlib import Path
import requests

BASE_URL = os.getenv("TRADEX_BASE_URL", "https://web.panalo.online")
SESSION_FILE = Path(os.getenv("TRADEX_TOKEN_FILE", Path.home() / ".tradex_session.json"))
LOG_FILE = Path.home() / ".tradex_client.log"
TIMEOUT = 5

ALLOWED_PREFIXES = tuple(os.getenv("TRADEX_ALLOWED_PREFIXES", "CRUDEOIL").split(","))
MAX_LOTS = int(os.getenv("TRADEX_MAX_LOTS", "1"))
MIN_ORDER_GAP_SEC = int(os.getenv("TRADEX_MIN_ORDER_GAP_SEC", "5"))
CRUDE_TOKEN = os.getenv("CRUDE_TOKEN", "576264")           # instrument token for current active CRUDEOIL DEC contract
DEFAULT_SYMBOL = os.getenv("CRUDE_SYMBOL", "CRUDEOIL26DECFUT")

EP = {
    "login": "/api/v1/user/login",
    "login_otp": "/api/v1/user/login/otp",
    "logout": "/api/v1/user/logout",
    "profile": "/api/v1/user/profile",
    "mcx_futopt": "/api/v1/marketdata/MCX/FutOpt",
    "contract": "/api/v1/contract/MCX",
    "cover": "/api/v1/orders/cover",        # unverified for futures
}
FIELDS = {  # snake_case, matching order_manager.py. trigger_price is a GUESS.
    "exchange": "exchange", "symbol": "symbol", "side": "transaction_type",
    "qty": "quantity", "price": "price", "trigger": "trigger_price",
    "order_type": "order_type", "product": "product",
}
_ov = Path(__file__).with_name("tradex_fields.json")
if _ov.exists():
    FIELDS.update(json.loads(_ov.read_text()))

logging.basicConfig(filename=str(LOG_FILE), level=logging.INFO, format="%(asctime)s %(message)s")


def token_expiry(token):
    try:
        p = token.split(".")[1]; p += "=" * (-len(p) % 4)
        exp = float(json.loads(base64.urlsafe_b64decode(p)).get("exp"))
        return exp / 1000.0 if exp > 1e11 else exp
    except Exception:
        return None

def token_valid(token):
    if not token:
        return False
    exp = token_expiry(token)
    return exp is None or exp > time.time() + 30

def load_session():
    try:
        return json.loads(SESSION_FILE.read_text())
    except Exception:
        return {}

def save_session(d):
    SESSION_FILE.write_text(json.dumps(d)); os.chmod(SESSION_FILE, 0o600)

def num(v, allow_zero_or_negative=False):
    try:
        f = float(v)
        if f != f or f == float("inf") or f == float("-inf"):
            return None
        return f if (allow_zero_or_negative or f > 0) else None
    except (TypeError, ValueError):
        return None


class Tradex:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({
            "User-Agent": "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36",
            "Content-Type": "application/json", "Accept": "application/json",
            "Origin": "https://app.panalo.online", "Referer": "https://app.panalo.online/",
        })
        self.token = load_session().get("access_token")
        if self.token:
            self._set_token(self.token)

    def _set_token(self, t):
        self.token = t
        self.s.headers["x-authorization-token"] = t
        self.s.headers["Authorization"] = f"Bearer {t}"

    def call(self, method, path, **kw):
        logging.info("%s %s", method, path)   # never log bodies/tokens
        r = self.s.request(method, BASE_URL + path, timeout=TIMEOUT, **kw)
        try:
            body = r.json()
        except ValueError:
            body = {"raw": r.text[:300]}
        if r.status_code >= 400:
            raise SystemExit(f"HTTP {r.status_code} from {path}: {json.dumps(body)[:300]}")
        return body

    def require_login(self):
        if not token_valid(self.token):
            raise SystemExit("Not logged in or token expired. Run: python3 tradex_client.py login")

    # ---- auth
    def login(self):
        login_id = os.getenv("TRADEX_LOGIN_ID") or input("Login ID: ").strip()
        pw = os.getenv("TRADEX_PASSWORD") or getpass.getpass("Password: ")
        resp = self.call("POST", EP["login"], json={"login_id": login_id, "password": pw})
        data = resp.get("data") or {}
        tok = data.get("auth_token") or data.get("token")
        if not tok:
            raise SystemExit("No token in response (OTP/PIN may be required): " + json.dumps(resp)[:300])
        self._set_token(tok)
        save_session({"access_token": tok})
        print(f"Logged in as {login_id}. Token saved to {SESSION_FILE}")

    def logout(self):
        try:
            self.call("POST", EP["logout"])
        finally:
            SESSION_FILE.unlink(missing_ok=True); print("Logged out.")

    def profile(self):
        self.require_login()
        return self.call("GET", EP["profile"])

    # ---- market data (parsing mirrors paper_engine.fetch_live_feed_from_tradex)
    def quote(self):
        self.require_login()
        d = (self.call("GET", EP["mcx_futopt"], params={"token": CRUDE_TOKEN}) or {}).get("data") or {}
        ltp, rb, ra = num(d.get("last_trade_price")), num(d.get("bid_price")), num(d.get("ask_price"))
        if not (ltp and rb and ra):
            raise SystemExit("Quote missing ltp/bid/ask (market closed or wrong CRUDE_TOKEN?)")
        bid = rb / 100 if rb > ltp * 10 else rb      # paise -> rupees
        ask = ra / 100 if ra > ltp * 10 else ra
        if bid > ask or abs(bid - ltp) > ltp * 0.05 or abs(ask - ltp) > ltp * 0.05:
            raise SystemExit(f"Implausible quote bid={bid} ask={ask} ltp={ltp}")
        return {"ltp": ltp, "bid": bid, "ask": ask, "spread": round(ask - bid, 2)}

    # ---- orders
    def cover_order(self, symbol, side, lots, sl, price, live):
        symbol = symbol.upper().split(":")[-1]
        validate(symbol, lots, sl)
        payload = {FIELDS["exchange"]: "MCX", FIELDS["symbol"]: symbol, FIELDS["side"]: side,
                   FIELDS["qty"]: lots, FIELDS["order_type"]: "LIMIT" if price else "MARKET",
                   FIELDS["price"]: price or 0, FIELDS["trigger"]: sl, FIELDS["product"]: "INTRADAY"}
        print("Payload:", json.dumps(payload, indent=2))
        if not live:
            print("DRY RUN: nothing sent. Verify the order endpoint/fields first, then use --live.")
            return None
        q = self.quote()
        print("Live quote:", q)
        if side == "BUY" and sl >= q["ask"]:
            raise SystemExit(f"Blocked: BUY stop-loss {sl} must be below ask {q['ask']}.")
        if side == "SELL" and sl <= q["bid"]:
            raise SystemExit(f"Blocked: SELL stop-loss {sl} must be above bid {q['bid']}.")
        sess = load_session()
        gap = time.time() - sess.get("last_order_ts", 0)
        if gap < MIN_ORDER_GAP_SEC:
            raise SystemExit(f"Blocked: {gap:.1f}s since last order (min {MIN_ORDER_GAP_SEC}s).")
        if input("Type 'yes' to place this LIVE order: ").strip().lower() != "yes":
            raise SystemExit("Cancelled.")
        resp = self.call("POST", EP["cover"], json=payload)
        sess["last_order_ts"] = time.time(); save_session(sess)
        logging.info("ORDER %s %s lots=%s sl=%s", side, symbol, lots, sl)
        return resp


def validate(symbol, lots, sl):
    s = symbol.upper()
    if not s.startswith(ALLOWED_PREFIXES):
        raise SystemExit(f"Blocked: {symbol} is not an allowed crude contract {ALLOWED_PREFIXES}.")
    if not s.endswith("FUT"):
        raise SystemExit("Blocked: only futures (symbol must end with FUT) are allowed.")
    if not (1 <= lots <= MAX_LOTS):
        raise SystemExit(f"Blocked: lots must be 1..{MAX_LOTS} (TRADEX_MAX_LOTS).")
    if not sl or sl <= 0:
        raise SystemExit("Blocked: a stop-loss trigger price is mandatory.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("login", "logout", "profile", "quote"):
        sub.add_parser(c)
    o = sub.add_parser("order", help="cover order on MCX crude futures")
    o.add_argument("--symbol", default=DEFAULT_SYMBOL)
    o.add_argument("--side", required=True, choices=["BUY", "SELL"])
    o.add_argument("--lots", type=int, default=1)
    o.add_argument("--sl", type=float, required=True, help="stop-loss trigger price")
    o.add_argument("--price", type=float, default=0, help="limit price; omit for market")
    o.add_argument("--live", action="store_true")
    a = ap.parse_args()
    t = Tradex()
    if a.cmd == "login": t.login()
    elif a.cmd == "logout": t.logout()
    elif a.cmd == "profile": print(json.dumps(t.profile(), indent=2))
    elif a.cmd == "quote": print(json.dumps(t.quote(), indent=2))
    elif a.cmd == "order":
        r = t.cover_order(a.symbol, a.side, a.lots, a.sl, a.price, a.live)
        if r is not None: print(json.dumps(r, indent=2))

if __name__ == "__main__":
    sys.exit(main())
