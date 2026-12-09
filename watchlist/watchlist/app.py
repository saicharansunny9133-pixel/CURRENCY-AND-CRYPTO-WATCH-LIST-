"""Currency and crypto watchlist.

Run:  python app.py   then open http://127.0.0.1:5000

Data sources (both free, no API key):
  - CoinGecko    crypto prices, 24h change, 7-day sparkline
  - Frankfurter  fiat exchange rates (European Central Bank reference rates)
"""

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
from flask import Flask, jsonify, render_template, request

BASE_DIR = Path(__file__).parent
STORE = BASE_DIR / "watchlist.json"

COINGECKO = "https://api.coingecko.com/api/v3"
FRANKFURTER = "https://api.frankfurter.dev/v1"

PRICE_CACHE_SECONDS = 60      # keeps us well inside CoinGecko's free rate limit
LIST_CACHE_SECONDS = 86400    # currency list rarely changes
REQUEST_TIMEOUT = 10

VS_CURRENCIES = ["usd", "eur", "gbp", "inr", "jpy", "aud", "cad"]

DEFAULT_WATCHLIST = {
    "vs": "usd",
    "crypto": ["bitcoin", "ethereum", "solana"],
    "fiat": [["EUR", "USD"], ["USD", "JPY"], ["GBP", "USD"]],
}

app = Flask(__name__)
store_lock = threading.Lock()
_cache = {}


# ---------------------------------------------------------------- helpers

def cached(key, ttl, fetch):
    """Return a fresh cached value, or fetch it. Falls back to stale data on error."""
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    try:
        value = fetch()
    except Exception:
        if hit:
            return hit[1]
        raise
    _cache[key] = (now, value)
    return value


def load_watchlist():
    with store_lock:
        if STORE.exists():
            try:
                return json.loads(STORE.read_text())
            except json.JSONDecodeError:
                pass
        return json.loads(json.dumps(DEFAULT_WATCHLIST))


def save_watchlist(data):
    with store_lock:
        STORE.write_text(json.dumps(data, indent=2))


def error(message, status=400):
    return jsonify({"error": message}), status


# ----------------------------------------------------------------- crypto

def fetch_crypto(ids, vs):
    if not ids:
        return []
    r = requests.get(
        f"{COINGECKO}/coins/markets",
        params={
            "vs_currency": vs,
            "ids": ",".join(ids),
            "sparkline": "true",
            "price_change_percentage": "24h",
        },
        timeout=REQUEST_TIMEOUT,
    )
    r.raise_for_status()
    by_id = {c["id"]: c for c in r.json()}
    rows = []
    for coin_id in ids:
        c = by_id.get(coin_id)
        if not c:
            continue
        spark = (c.get("sparkline_in_7d") or {}).get("price") or []
        rows.append({
            "id": c["id"],
            "name": c["name"],
            "symbol": c["symbol"].upper(),
            "image": c.get("image"),
            "price": c.get("current_price"),
            "change": c.get("price_change_percentage_24h"),
            "spark": spark[::4],  # 168 hourly points -> 42
        })
    return rows


def get_crypto(ids, vs):
    key = f"crypto:{vs}:{','.join(ids)}"
    return cached(key, PRICE_CACHE_SECONDS, lambda: fetch_crypto(ids, vs))


# ------------------------------------------------------------------- fiat

def get_currencies():
    def fetch():
        r = requests.get(f"{FRANKFURTER}/currencies", timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
        return r.json()
    return cached("currencies", LIST_CACHE_SECONDS, fetch)


def fetch_pair(base, quote):
    start = date.today() - timedelta(days=12)
    r = requests.get(
        f"{FRANKFURTER}/{start.isoformat()}..",
        params={"base": base, "symbols": quote},
        timeout=REQUEST_TIMEOUT,
    )
    r.raise_for_status()
    rates = r.json().get("rates", {})
    series = [rates[d][quote] for d in sorted(rates) if quote in rates[d]][-8:]
    if not series:
        return None
    change = None
    if len(series) >= 2 and series[-2]:
        change = (series[-1] / series[-2] - 1) * 100
    names = get_currencies()
    return {
        "id": f"{base}-{quote}",
        "base": base,
        "quote": quote,
        "name": f"{base} / {quote}",
        "detail": f"{names.get(base, base)} to {names.get(quote, quote)}",
        "price": series[-1],
        "change": change,
        "spark": series,
    }


def get_pair(base, quote):
    return cached(f"pair:{base}:{quote}", PRICE_CACHE_SECONDS,
                  lambda: fetch_pair(base, quote))


# -------------------------------------------------------------------- API

@app.get("/")
def index():
    return render_template("index.html", vs_options=VS_CURRENCIES)


@app.get("/api/watchlist")
def api_watchlist():
    wl = load_watchlist()
    out = {
        "vs": wl["vs"],
        "crypto": [],
        "fiat": [],
        "errors": {},
        "updated": datetime.now(timezone.utc).isoformat(),
    }

    try:
        out["crypto"] = get_crypto(wl["crypto"], wl["vs"])
    except Exception:
        out["errors"]["crypto"] = (
            "Couldn't load crypto prices. CoinGecko may be rate-limiting; "
            "it will retry on the next refresh.")

    def pair(p):
        try:
            return get_pair(p[0], p[1])
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = list(pool.map(pair, wl["fiat"]))
    out["fiat"] = [r for r in rows if r]
    if wl["fiat"] and not out["fiat"]:
        out["errors"]["fiat"] = "Couldn't load exchange rates. Retrying on the next refresh."

    return jsonify(out)


@app.get("/api/search")
def api_search():
    q = request.args.get("q", "").strip()
    if len(q) < 2:
        return jsonify([])
    try:
        r = requests.get(f"{COINGECKO}/search", params={"query": q},
                         timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
    except requests.RequestException:
        return error("Search is unavailable right now. Try again in a minute.", 502)
    coins = r.json().get("coins", [])[:8]
    return jsonify([
        {"id": c["id"], "name": c["name"], "symbol": c["symbol"].upper(),
         "thumb": c.get("thumb")}
        for c in coins
    ])


@app.get("/api/currencies")
def api_currencies():
    try:
        return jsonify(get_currencies())
    except requests.RequestException:
        return error("Couldn't load the currency list.", 502)


@app.post("/api/crypto")
def api_add_crypto():
    coin_id = str((request.get_json(silent=True) or {}).get("id", "")).strip().lower()
    if not re.fullmatch(r"[a-z0-9-]{1,64}", coin_id):
        return error("That isn't a valid coin.")
    wl = load_watchlist()
    if coin_id in wl["crypto"]:
        return error("That coin is already on your watchlist.", 409)
    try:
        if not fetch_crypto([coin_id], wl["vs"]):
            return error("CoinGecko has no price for that coin.", 404)
    except requests.RequestException:
        return error("Couldn't reach CoinGecko. Try again in a minute.", 502)
    wl["crypto"].append(coin_id)
    save_watchlist(wl)
    return jsonify({"ok": True})


@app.delete("/api/crypto/<coin_id>")
def api_remove_crypto(coin_id):
    wl = load_watchlist()
    wl["crypto"] = [c for c in wl["crypto"] if c != coin_id]
    save_watchlist(wl)
    return jsonify({"ok": True})


@app.post("/api/fiat")
def api_add_fiat():
    body = request.get_json(silent=True) or {}
    base = str(body.get("base", "")).upper()
    quote = str(body.get("quote", "")).upper()
    try:
        known = get_currencies()
    except requests.RequestException:
        return error("Couldn't load the currency list.", 502)
    if base not in known or quote not in known:
        return error("Choose two supported currencies.")
    if base == quote:
        return error("Choose two different currencies.")
    wl = load_watchlist()
    if [base, quote] in wl["fiat"]:
        return error(f"{base} / {quote} is already on your watchlist.", 409)
    wl["fiat"].append([base, quote])
    save_watchlist(wl)
    return jsonify({"ok": True})


@app.delete("/api/fiat/<pair_id>")
def api_remove_fiat(pair_id):
    base, _, quote = pair_id.partition("-")
    wl = load_watchlist()
    wl["fiat"] = [p for p in wl["fiat"] if p != [base, quote]]
    save_watchlist(wl)
    return jsonify({"ok": True})


@app.post("/api/vs")
def api_set_vs():
    vs = str((request.get_json(silent=True) or {}).get("vs", "")).lower()
    if vs not in VS_CURRENCIES:
        return error("Unsupported currency.")
    wl = load_watchlist()
    wl["vs"] = vs
    save_watchlist(wl)
    return jsonify({"ok": True})


if __name__ == "__main__":
    app.run(debug=True)
