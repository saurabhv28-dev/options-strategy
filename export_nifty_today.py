import csv, json, os, sys
try:
    import psycopg2
except ImportError:
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "psycopg2-binary", "-q"])
    import psycopg2

DB = dict(host="127.0.0.1", port=5433, dbname="intelligence",
          user="options", password="local-research-only")
SESSION_DATE = "2026-11-30"
LOT_SIZE = 25  # NIFTY lot size
SPOT_TOKEN = 256265  # NIFTY 50

conn = psycopg2.connect(**DB)
cur = conn.cursor()

# Find nearest expiry for NIFTY options
cur.execute("""
    SELECT DISTINCT expiry FROM feed_instruments
    WHERE session_date = %s AND name = 'NIFTY' AND kind IN ('CE','PE')
    ORDER BY expiry
""", (SESSION_DATE,))
expiries = [r[0] for r in cur.fetchall()]
nearest_expiry = expiries[0]
print(f"Expiry: {nearest_expiry} (from {len(expiries)} available)")

# Get opening spot for ATM strike
cur.execute("""
    SELECT minute, close FROM feed_bars
    WHERE session_date = %s AND instrument_token = %s
    ORDER BY minute LIMIT 1
""", (SESSION_DATE, SPOT_TOKEN))
open_spot = float(cur.fetchone()[1])
atm_strike = round(open_spot / 50) * 50  # NIFTY strikes in 50s
print(f"Open: {open_spot}, ATM: {atm_strike}")

# Find CE/PE tokens
cur.execute("""
    SELECT instrument_token, kind, strike, tradingsymbol
    FROM feed_instruments
    WHERE session_date = %s AND name = 'NIFTY' AND expiry = %s
          AND strike = %s AND kind IN ('CE','PE')
""", (SESSION_DATE, nearest_expiry, atm_strike))
instruments = {r[1]: (r[0], float(r[2]), r[3]) for r in cur.fetchall()}

if 'CE' not in instruments or 'PE' not in instruments:
    for offset in [50, -50, 100, -100]:
        alt = atm_strike + offset
        cur.execute("""
            SELECT instrument_token, kind, strike, tradingsymbol
            FROM feed_instruments
            WHERE session_date = %s AND name = 'NIFTY' AND expiry = %s
                  AND strike = %s AND kind IN ('CE','PE')
        """, (SESSION_DATE, nearest_expiry, alt))
        found = {r[1]: (r[0], float(r[2]), r[3]) for r in cur.fetchall()}
        if 'CE' in found and 'PE' in found:
            instruments = found
            atm_strike = alt
            print(f"Using nearby strike {alt}")
            break

ce_token, ce_strike, ce_sym = instruments['CE']
pe_token, pe_strike, pe_sym = instruments['PE']
print(f"CE: {ce_sym}, PE: {pe_sym}")

# Pull joined minute bars
cur.execute("""
    SELECT s.minute, s.close AS spot, c.close AS call_ltp, p.close AS put_ltp
    FROM feed_bars s
    JOIN feed_bars c ON c.minute = s.minute AND c.instrument_token = %s AND c.session_date = %s
    JOIN feed_bars p ON p.minute = s.minute AND p.instrument_token = %s AND p.session_date = %s
    WHERE s.instrument_token = %s AND s.session_date = %s
    ORDER BY s.minute
""", (ce_token, SESSION_DATE, pe_token, SESSION_DATE, SPOT_TOKEN, SESSION_DATE))
rows = cur.fetchall()
conn.close()
print(f"Bars: {len(rows)}")

out_dir = "backend\\synth\\nifty_today_feed"
os.makedirs(out_dir, exist_ok=True)
feed_name = f"today_{SESSION_DATE}_NIFTY_{int(atm_strike)}.csv"
feed_path = os.path.join(out_dir, feed_name)

first_spot = float(rows[0][1])
with open(feed_path, "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["timestamp","spot","call_strike","call_ltp","call_qty",
                "put_strike","put_ltp","put_qty","pnl","spot_change"])
    for minute, spot, call_ltp, put_ltp in rows:
        sf = float(spot); cf = float(call_ltp); pf = float(put_ltp)
        ts = minute.strftime("%Y-%m-%d %H:%M:%S")
        w.writerow([ts, sf, int(ce_strike), cf, LOT_SIZE,
                    int(pe_strike), pf, LOT_SIZE, 0.0, round(sf - first_spot, 2)])

manifest = {"feeds": [feed_name], "source": "PostgreSQL feed_bars",
            "session_date": SESSION_DATE, "instrument": "NIFTY",
            "atm_strike": int(atm_strike), "ce_symbol": ce_sym, "pe_symbol": pe_sym,
            "expiry": str(nearest_expiry), "bars": len(rows)}
with open(os.path.join(out_dir, "manifest.json"), "w") as f:
    json.dump(manifest, f, indent=2)

print(f"Done: {feed_path} ({len(rows)} rows)")
