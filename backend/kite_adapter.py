"""Kite boundary: market data, history, and (only when Real mode is switched on) funds, margins, positions and LIMIT orders.

Order methods are called only by backend/live_broker.py, which refuses unless KITE_LIVE_ORDERS_ENABLED=true."""
import os
import logging
from pathlib import Path
from datetime import datetime, timezone
from dotenv import load_dotenv

CALLBACK = 'http://127.0.0.1:8765/kite/callback'
UI = 'http://localhost:5173/login'

def normalize_stream_ticks(ticks):
    """SDK binary epochs become host-local naive datetime, unlike REST IST times."""
    normalized = []
    for tick in ticks:
        row = dict(tick)
        for key in ('exchange_timestamp', 'last_trade_time'):
            value = row.get(key)
            if isinstance(value, datetime):
                row[key] = value.astimezone(timezone.utc)
        normalized.append(row)
    return normalized

def on_reactor(action):
    """All socket lifecycle operations belong to Twisted's thread once running."""
    from twisted.internet import reactor
    if reactor.running:
        reactor.callFromThread(action)
    else:
        action()  # Initial connect starts the single reactor via threaded=True.

class Settings:
    def __init__(self, env=None):
        if env is None:
            path = Path(__file__).parent / '.env'
            if not path.is_file(): path = Path(__file__).parent / 'env'
            load_dotenv(path, override=False, encoding='utf-8-sig')
            env = os.environ
        self.enabled = env.get('KITE_ENABLED', 'false').lower() == 'true'
        self.key = env.get('KITE_API_KEY', '')
        self.secret = env.get('KITE_API_SECRET', '')
        self.redirect = env.get('KITE_REDIRECT_URL', '')
        self.configured = bool(self.enabled and self.key and self.secret)
        self.error = 'CONFIGURATION_ERROR' if self.configured and self.redirect != CALLBACK else None
        self.symbols = {'NIFTY': env.get('KITE_NIFTY_SYMBOL', 'NIFTY 50'), 'BANKNIFTY': env.get('KITE_BANKNIFTY_SYMBOL', 'NIFTY BANK')}
        self.vix_symbol = env.get('KITE_VIX_SYMBOL', 'INDIA VIX')
        self.max_age = float(env.get('KITE_MAX_QUOTE_AGE_SECONDS', '10'))
        self.max_skew = float(env.get('KITE_MAX_QUOTE_SKEW_SECONDS', '3'))

class KiteAdapter:
    def __init__(self, settings):
        self.settings = settings
        # SDK error strings can contain authenticated URLs; use collector event codes.
        logging.getLogger("kiteconnect.ticker").disabled = True
        logging.getLogger("kiteconnect.connect").disabled = True
        self._client = None
        self._token = None

    @property
    def client(self):
        if self._client is None:
            from kiteconnect import KiteConnect
            self._client = KiteConnect(api_key=self.settings.key, timeout=10)
        return self._client

    def login_url(self):
        return self.client.login_url()

    def exchange(self, request_token):
        result = self.client.generate_session(request_token, api_secret=self.settings.secret)
        self._token = result['access_token']
        self.client.set_access_token(self._token)
        # Identity, tokens and the full broker response never leave this boundary.

    def instruments(self):
        return self.client.instruments('NSE') + self.client.instruments('NFO')

    def quote(self, keys):
        return self.client.quote(keys)

    def historical(self, token, start, end, interval):
        return self.client.historical_data(token, start, end, interval)

    # ---- Real execution (M6.1). Read-only calls first; order calls are IP-whitelisted by Zerodha.
    def margins(self, segment):
        return self.client.margins(segment)

    def basket_margins(self, orders, consider_positions=True):
        return self.client.basket_order_margins(orders, consider_positions=consider_positions, mode='compact')

    def positions(self):
        return self.client.positions()

    def place(self, tradingsymbol, side, quantity, price, product, tag):
        c = self.client
        return c.place_order(variety=c.VARIETY_REGULAR, exchange=c.EXCHANGE_NFO, tradingsymbol=tradingsymbol, transaction_type=side,
                             quantity=int(quantity), product=product, order_type=c.ORDER_TYPE_LIMIT, price=float(price), validity=c.VALIDITY_DAY, tag=tag)

    def history(self, order_id):
        return self.client.order_history(order_id)

    def cancel(self, order_id):
        return self.client.cancel_order(self.client.VARIETY_REGULAR, order_id)

    def ticker(self):
        from kiteconnect import KiteTicker
        return KiteTicker(self.settings.key, self._token, reconnect=True, reconnect_max_tries=10, reconnect_max_delay=30)

    def clear(self):
        self._token = None
        if self._client is not None: self._client.set_access_token(None)
