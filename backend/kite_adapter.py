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
        self.use_access_token(result['access_token'])

    @property
    def access_token(self):
        return self._token

    def use_access_token(self, token):
        self.client.set_access_token(token)
        self._token = token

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

    # ---- Cash (equity) segment
    def holdings(self):
        return self.client.holdings()

    def orders(self):
        return self.client.orders()

    def place_equity(self, tradingsymbol, side, quantity, order_type, product, price=None, trigger_price=None, exchange='NSE'):
        c = self.client
        exchange_const = c.EXCHANGE_NSE if exchange == 'NSE' else c.EXCHANGE_BSE
        ot = {'LIMIT': c.ORDER_TYPE_LIMIT, 'MARKET': c.ORDER_TYPE_MARKET, 'SL': c.ORDER_TYPE_SL, 'SL-M': c.ORDER_TYPE_SLM}[order_type]
        kwargs = dict(variety=c.VARIETY_REGULAR, exchange=exchange_const, tradingsymbol=tradingsymbol, transaction_type=side,
                      quantity=int(quantity), product=product, order_type=ot, validity=c.VALIDITY_DAY)
        if price is not None:
            kwargs['price'] = float(price)
        if trigger_price is not None:
            kwargs['trigger_price'] = float(trigger_price)
        return c.place_order(**kwargs)

    def modify_equity(self, order_id, **kwargs):
        c = self.client
        mod = dict(variety=c.VARIETY_REGULAR, order_id=order_id)
        if 'quantity' in kwargs:
            mod['quantity'] = int(kwargs['quantity'])
        if 'price' in kwargs:
            mod['price'] = float(kwargs['price'])
        if 'trigger_price' in kwargs:
            mod['trigger_price'] = float(kwargs['trigger_price'])
        if 'order_type' in kwargs:
            ot = {'LIMIT': c.ORDER_TYPE_LIMIT, 'MARKET': c.ORDER_TYPE_MARKET, 'SL': c.ORDER_TYPE_SL, 'SL-M': c.ORDER_TYPE_SLM}[kwargs['order_type']]
            mod['order_type'] = ot
        return c.modify_order(**mod)

    def clear(self):
        self._token = None
        if self._client is not None: self._client.set_access_token(None)
