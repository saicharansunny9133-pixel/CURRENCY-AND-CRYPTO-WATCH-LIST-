# Currency and crypto watchlist

A small Flask website that tracks crypto prices and currency exchange rates.
No API keys needed.

## Run it

    python -m venv .venv
    source .venv/bin/activate        # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    python app.py

Open http://127.0.0.1:5000

## What it does

- Crypto: price, 24h change and a 7-day sparkline (CoinGecko). Search any coin and add it.
- Currencies: any pair, with the latest rate, change since the previous published day, and a recent trend (Frankfurter, ECB reference rates).
- Your watchlist is saved in `watchlist.json` next to `app.py`.
- Prices refresh every minute and are cached on the server for 60 seconds to stay inside CoinGecko's free rate limit.

## Files

- `app.py`: Flask server and JSON API
- `templates/index.html`: the page (HTML, CSS and JavaScript)
- `watchlist.json`: created on first change
