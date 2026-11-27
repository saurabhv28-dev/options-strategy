"""M6.1 real execution through Kite: funds, basket margin, the static-IP rule and marketable LIMIT orders.

Off unless the server sets KITE_LIVE_ORDERS_ENABLED=true. Nothing here runs in Paper mode. Orders are LIMIT
(Kite SDK 5.0.1 has no market_protection, which market orders now need), priced through the touch by a small
buffer, sliced by the exchange freeze quantity and paced under Kite's 10 orders/second limit. Unfilled remainders
are cancelled after a timeout so a run never holds a stray open order.
"""
import ipaddress
import math
import threading
import time
import urllib.request
from datetime import timezone, datetime

TERMINAL = ('COMPLETE', 'REJECTED', 'CANCELLED')
FUNDS_TTL = 30
IP_TTL = 120
MARGIN_TTL = 60


class BrokerError(Exception):
    def __init__(self, code, message=''):
        super().__init__(code)
        self.code, self.message = code, str(message)[:300]


def classify(exc):
    """Map a Kite SDK exception to a stable code. SDK messages are API text, never tokens."""
    msg = str(exc)
    low = msg.lower()
    if 'ip' in low and 'not allowed' in low:
        return BrokerError('STATIC_IP_REJECTED', msg)
    if 'token' in low and ('invalid' in low or 'expired' in low) or type(exc).__name__ == 'TokenException':
        return BrokerError('KITE_SESSION_EXPIRED', 'Kite session expired; log in again')
    if '429' in low or 'too many' in low:
        return BrokerError('RATE_LIMITED', msg)
    if 'margin' in low or 'insufficient' in low:
        return BrokerError('INSUFFICIENT_FUNDS', msg)
    return BrokerError('BROKER_ERROR', msg)


def round_tick(price, tick, up):
    steps = price / tick
    steps = math.ceil(steps - 1e-9) if up else math.floor(steps + 1e-9)
    return round(max(steps, 1) * tick, 2)


def inr(v):
    """Indian digit grouping: 412850 -> ₹4,12,850."""
    n = str(int(round(abs(v))))
    head, tail = n[:-3], n[-3:]
    while len(head) > 2:
        tail = head[-2:] + ',' + tail
        head = head[:-2]
    return ('-' if v < 0 else '') + '₹' + (head + ',' + tail if head else tail)


def public_ip(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'options-intelligence'}), timeout=5) as r:
        text = r.read(64).decode().strip()
    return str(ipaddress.ip_address(text))


class LiveBroker:
    def __init__(self, market, env, ip_probe=None, sleep=time.sleep, monotonic=time.monotonic):
        self.market = market
        flag = lambda k: env.get(k, 'false').strip().lower() == 'true'
        self.enabled = flag('KITE_LIVE_ORDERS_ENABLED')
        self.full_auto = flag('EXEC_LIVE_FULL_AUTO')
        ips = []
        for k in ('KITE_STATIC_IP', 'KITE_STATIC_IP_BACKUP'):
            v = env.get(k, '').strip()
            if v:
                try:
                    ips.append(str(ipaddress.ip_address(v)))
                except ValueError:
                    ips.append('INVALID:' + v[:45])
        self.static_ips = ips
        self.ip_url = env.get('KITE_IP_CHECK_URL', 'https://api.ipify.org')
        self.product = env.get('EXEC_LIVE_PRODUCT', 'NRML').upper() if env.get('EXEC_LIVE_PRODUCT', 'NRML').upper() in ('NRML', 'MIS') else 'NRML'
        self.buffer_pct = float(env.get('EXEC_LIVE_LIMIT_BUFFER_PCT', '3'))
        self.fill_timeout = float(env.get('EXEC_LIVE_FILL_TIMEOUT_SECONDS', '15'))
        self.margin_buffer_pct = float(env.get('EXEC_LIVE_MARGIN_BUFFER_PCT', '10'))
        self.freeze = {'NIFTY': int(env.get('EXEC_FREEZE_QTY_NIFTY', '1800')), 'BANKNIFTY': int(env.get('EXEC_FREEZE_QTY_BANKNIFTY', '900'))}
        self.ip_probe = ip_probe or (lambda: public_ip(self.ip_url))
        self.sleep, self.monotonic = sleep, monotonic
        self.lock = threading.Lock()
        self._ip = self._funds = None
        self._margins = {}
        self.last_place = 0.0

    @property
    def adapter(self):
        return self.market.adapter

    # ------------------------------------------------------------ checks
    def ip_status(self, force=False):
        now = self.monotonic()
        with self.lock:
            cached = self._ip
        if force or not cached or now - cached[0] > IP_TTL:
            try:
                current, error = self.ip_probe(), None
            except Exception as exc:  # network or parse failure
                current, error = None, type(exc).__name__
            cached = (now, current, error)
            with self.lock:
                self._ip = cached
        _, current, error = cached
        if not self.static_ips:
            status = 'NOT_CONFIGURED'
        elif any(ip.startswith('INVALID:') for ip in self.static_ips):
            status = 'INVALID_CONFIG'
        elif current is None:
            status = 'UNVERIFIED'
        else:
            status = 'MATCH' if current in self.static_ips else 'MISMATCH'
        return dict(status=status, current_ip=current, registered=self.static_ips, probe_error=error, check_url=self.ip_url)

    def funds(self, force=False):
        """Equity-segment funds. Kite: net = cash available for trading; available.live_balance = current balance."""
        now = self.monotonic()
        with self.lock:
            cached = self._funds
        if not force and cached and now - cached[0] <= FUNDS_TTL:
            return cached[1]
        if not self.market.authenticated:
            return dict(status='KITE_NOT_AUTHENTICATED')
        try:
            m = self.adapter.margins('equity')
        except Exception as exc:
            e = classify(exc)
            return dict(status=e.code, message=e.message)
        avail, used = m.get('available') or {}, m.get('utilised') or {}
        out = dict(status='OK', available_rupees=float(m.get('net') or 0), cash_rupees=float(avail.get('cash') or 0),
                   live_balance_rupees=float(avail.get('live_balance') or 0), collateral_rupees=float(avail.get('collateral') or 0),
                   used_rupees=float(used.get('debits') or 0), span_rupees=float(used.get('span') or 0), exposure_rupees=float(used.get('exposure') or 0),
                   as_of=datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'))
        with self.lock:
            self._funds = (now, out)
        return out

    def margin(self, orders, cache_key=None, consider_positions=True):
        """Kite basket margin for [dict(tradingsymbol, side, quantity, price)]. Real orders count existing Kite positions
        (hedge benefit); Paper uses consider_positions=False so the real account never changes a paper margin."""
        now = self.monotonic()
        if cache_key is not None:
            cache_key = (cache_key, bool(consider_positions))
            with self.lock:
                hit = self._margins.get(cache_key)
            if hit and now - hit[0] <= MARGIN_TTL:
                return hit[1]
        if not self.market.authenticated:
            return dict(status='KITE_NOT_AUTHENTICATED')
        body = [dict(exchange='NFO', tradingsymbol=o['tradingsymbol'], transaction_type=o['side'], variety='regular', product=self.product,
                     order_type='LIMIT', quantity=int(o['quantity']), price=float(o['price']), trigger_price=0) for o in orders]
        try:
            r = self.adapter.basket_margins(body, consider_positions=bool(consider_positions))
        except Exception as exc:
            e = classify(exc)
            return dict(status=e.code, message=e.message)
        out = dict(status='OK', initial_rupees=round(float((r.get('initial') or {}).get('total') or 0), 2),
                   required_rupees=round(float((r.get('final') or {}).get('total') or 0), 2))
        out['hedge_benefit_rupees'] = round(out['initial_rupees'] - out['required_rupees'], 2)
        if cache_key is not None:
            with self.lock:
                self._margins[cache_key] = (now, out)
                if len(self._margins) > 64:
                    self._margins.pop(next(iter(self._margins)))
        return out

    def affordability(self, orders, cache_key=None):
        """Required margin against available funds, with the configured safety buffer."""
        m = self.margin(orders, cache_key)
        f = self.funds()
        out = dict(margin=m, funds=f, buffer_pct=self.margin_buffer_pct, status=m['status'] if m['status'] != 'OK' else f['status'])
        if m['status'] == 'OK' and f['status'] == 'OK':
            need = m['required_rupees'] * (1 + self.margin_buffer_pct / 100)
            out.update(required_with_buffer_rupees=round(need, 2), available_rupees=f['available_rupees'],
                       shortfall_rupees=round(max(0.0, need - f['available_rupees']), 2), sufficient=need <= f['available_rupees'],
                       status='OK' if need <= f['available_rupees'] else 'INSUFFICIENT_MARGIN')
        return out

    def paper_affordability(self, orders, available, cache_key=None):
        """Paper: the same Kite basket margin a real order would need (without real positions), checked against the
        paper account's available funds with the same safety buffer."""
        m = self.margin(orders, cache_key, consider_positions=False)
        out = dict(margin=m, buffer_pct=self.margin_buffer_pct, available_rupees=round(available, 2), status=m['status'], book='PAPER')
        if m['status'] == 'OK':
            need = m['required_rupees'] * (1 + self.margin_buffer_pct / 100)
            out.update(required_with_buffer_rupees=round(need, 2), shortfall_rupees=round(max(0.0, need - available), 2), sufficient=need <= available,
                       status='OK' if need <= available else 'INSUFFICIENT_MARGIN')
        return out

    def live_checks(self, force=False):
        """What must pass before Real mode can place an order."""
        ip = self.ip_status(force)
        funds = self.funds(force) if self.market.authenticated else dict(status='KITE_NOT_AUTHENTICATED')
        checks = [
            dict(key='SERVER_SWITCH', label='Real orders enabled on the server (KITE_LIVE_ORDERS_ENABLED)', ok=self.enabled,
                 detail=None if self.enabled else 'Set KITE_LIVE_ORDERS_ENABLED=true in backend/.env and restart the API'),
            dict(key='KITE_LOGIN', label='Kite logged in for today', ok=bool(self.market.authenticated),
                 detail=None if self.market.authenticated else 'Log in to Kite from Settings'),
            dict(key='STATIC_IP', label='Server IP matches the IP registered with Zerodha', ok=ip['status'] == 'MATCH',
                 detail={'MATCH': 'Current IP %s is registered' % ip['current_ip'],
                         'NOT_CONFIGURED': 'Set KITE_STATIC_IP to the IP whitelisted on developers.kite.trade',
                         'INVALID_CONFIG': 'KITE_STATIC_IP is not a valid IP address',
                         'UNVERIFIED': 'Could not read the server public IP (%s)' % (ip['probe_error'] or 'unknown'),
                         'MISMATCH': 'Server is on %s but Zerodha has %s; Kite will reject orders' % (ip['current_ip'], ', '.join(ip['registered']))}[ip['status']]),
            dict(key='FUNDS', label='Funds readable and above zero', ok=funds.get('status') == 'OK' and funds.get('available_rupees', 0) > 0,
                 detail=('Available ' + inr(funds['available_rupees'])) if funds.get('status') == 'OK' else funds.get('message') or funds.get('status')),
        ]
        return dict(checks=checks, ok=all(c['ok'] for c in checks), ip=ip, funds=funds)

    # ------------------------------------------------------------ orders
    def limit_price(self, action, quote, tick):
        """Marketable limit: buy above the ask, sell below the bid, by buffer_pct (at least two ticks)."""
        tick = tick or 0.05
        ref = (quote.get('ask') if action == 'BUY' else quote.get('bid')) or quote.get('ltp')
        if not ref:
            return None
        pad = max(ref * self.buffer_pct / 100, 2 * tick)
        return round_tick(ref + pad, tick, True) if action == 'BUY' else round_tick(max(ref - pad, tick), tick, False)

    def slices(self, index, quantity, lot):
        cap = max(lot, (self.freeze.get(index, quantity) // lot) * lot) if lot else quantity
        out, left = [], quantity
        while left > 0:
            out.append(min(cap, left))
            left -= out[-1]
        return out

    def _pace(self):
        wait = 0.12 - (self.monotonic() - self.last_place)
        if wait > 0:
            self.sleep(wait)
        self.last_place = self.monotonic()

    def place(self, order, tag, index, lot, record):
        """Place one leg (sliced), wait for fills, cancel any remainder. record(dict) persists each broker order.

        Returns dict(status COMPLETE|PARTIAL|NOT_FILLED|REJECTED, filled_quantity, average_price, orders, message)."""
        placed = []
        for qty in self.slices(index, int(order['quantity']), lot):
            self._pace()
            row = dict(tradingsymbol=order['tradingsymbol'], side=order['side'], quantity=qty, limit_price=order['limit'], product=self.product, tag=tag,
                       broker_order_id=None, status='SENT', filled_quantity=0, average_price=None, message=None)
            try:
                row['broker_order_id'] = str(self.adapter.place(tradingsymbol=order['tradingsymbol'], side=order['side'], quantity=qty, price=order['limit'],
                                                                product=self.product, tag=tag))
            except Exception as exc:
                e = classify(exc)
                row.update(status='REJECTED', message='%s: %s' % (e.code, e.message))
                record(row)
                placed.append(row)
                break
            record(row)
            placed.append(row)
        deadline = self.monotonic() + self.fill_timeout
        for row in placed:
            if not row['broker_order_id']:
                continue
            while True:
                self._poll(row)
                if row['status'] in TERMINAL:
                    break
                if self.monotonic() >= deadline:
                    try:
                        self.adapter.cancel(row['broker_order_id'])
                    except Exception as exc:
                        row['message'] = 'Cancel failed: %s' % classify(exc).message
                    self.sleep(0.5)
                    self._poll(row)
                    if row['status'] not in TERMINAL:
                        row['message'] = (row['message'] or '') + ' Still open at broker after cancel; check Kite.'
                        row['status'] = 'UNKNOWN'
                    break
                self.sleep(0.5)
            record(row)
        filled = sum(r['filled_quantity'] for r in placed)
        value = sum(r['filled_quantity'] * (r['average_price'] or 0) for r in placed)
        avg = round(value / filled, 4) if filled else None
        want = int(order['quantity'])
        if filled >= want:
            status = 'COMPLETE'
        elif filled > 0:
            status = 'PARTIAL'
        elif any(r['status'] == 'REJECTED' for r in placed):
            status = 'REJECTED'
        else:
            status = 'NOT_FILLED'
        message = next((r['message'] for r in placed if r['message']), None)
        if any(r['status'] == 'UNKNOWN' for r in placed):
            status = 'PARTIAL' if filled else 'UNKNOWN'
        return dict(status=status, filled_quantity=filled, average_price=avg, orders=placed, message=message)

    def _poll(self, row):
        try:
            hist = self.adapter.history(row['broker_order_id'])
        except Exception as exc:
            row['message'] = classify(exc).message
            return
        if not hist:
            return
        last = hist[-1]
        row['status'] = str(last.get('status') or row['status']).upper()
        row['filled_quantity'] = int(last.get('filled_quantity') or 0)
        row['average_price'] = float(last['average_price']) if last.get('average_price') else None
        if last.get('status_message'):
            row['message'] = str(last['status_message'])[:300]

    def positions(self):
        if not self.market.authenticated:
            return dict(status='KITE_NOT_AUTHENTICATED', positions=[])
        try:
            p = self.adapter.positions()
        except Exception as exc:
            e = classify(exc)
            return dict(status=e.code, message=e.message, positions=[])
        rows = [dict(tradingsymbol=r.get('tradingsymbol'), exchange=r.get('exchange'), product=r.get('product'), quantity=int(r.get('quantity') or 0),
                     average_price=r.get('average_price'), last_price=r.get('last_price'), pnl_rupees=r.get('pnl'), m2m_rupees=r.get('m2m'))
                for r in (p.get('net') or []) if r.get('exchange') == 'NFO']
        return dict(status='OK', positions=rows)

    def status(self):
        return dict(enabled=self.enabled, full_auto_allowed=self.full_auto, product=self.product, limit_buffer_pct=self.buffer_pct,
                    fill_timeout_seconds=self.fill_timeout, margin_buffer_pct=self.margin_buffer_pct, freeze_quantity=self.freeze,
                    static_ips=self.static_ips, order_type='LIMIT')
