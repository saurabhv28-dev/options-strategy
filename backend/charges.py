"""Zerodha F&O (NSE index options) charges, applied to every Paper and Real fill alike.

Rates (Zerodha's published schedule, checked Nov 2026; each one can be overridden in backend/.env when Zerodha or NSE
changes them):
  brokerage      Rs 20 per executed order (flat for options)        CHARGES_BROKERAGE_PER_ORDER
  STT            0.1% of premium, sell side only                     CHARGES_STT_SELL_PCT
  exchange txn   0.03503% of premium (NSE)                           CHARGES_EXCHANGE_PCT
  SEBI fee       Rs 10 per crore of premium                          CHARGES_SEBI_PER_CRORE
  stamp duty     0.003% of premium, buy side only                    CHARGES_STAMP_BUY_PCT
  GST            18% on brokerage + exchange txn + SEBI fee          CHARGES_GST_PCT
"""
import os

DEFAULT_RATES = dict(brokerage_per_order=20.0, stt_sell_pct=0.1, exchange_pct=0.03503, sebi_per_crore=10.0, stamp_buy_pct=0.003, gst_pct=18.0)
ENV_KEYS = dict(brokerage_per_order='CHARGES_BROKERAGE_PER_ORDER', stt_sell_pct='CHARGES_STT_SELL_PCT', exchange_pct='CHARGES_EXCHANGE_PCT',
                sebi_per_crore='CHARGES_SEBI_PER_CRORE', stamp_buy_pct='CHARGES_STAMP_BUY_PCT', gst_pct='CHARGES_GST_PCT')
RATES_CHECKED = '2026-11'


def rates_from(env=None):
    env = os.environ if env is None else env
    out = dict(DEFAULT_RATES)
    for k, name in ENV_KEYS.items():
        v = (env.get(name) or '').strip()
        if v:
            try:
                out[k] = float(v)
            except ValueError:
                pass
    return out


def order_charges(side, price, quantity, orders=1, rates=None):
    """Charges in rupees for one fill: `quantity` units at `price` premium, sent as `orders` executed orders (freeze-qty slices)."""
    r = rates or DEFAULT_RATES
    turnover = float(price) * int(quantity)
    brokerage = r['brokerage_per_order'] * max(1, int(orders))
    stt = turnover * r['stt_sell_pct'] / 100 if side == 'SELL' else 0.0
    exchange = turnover * r['exchange_pct'] / 100
    sebi = turnover * r['sebi_per_crore'] / 1e7
    stamp = turnover * r['stamp_buy_pct'] / 100 if side == 'BUY' else 0.0
    gst = (brokerage + exchange + sebi) * r['gst_pct'] / 100
    parts = dict(brokerage=brokerage, stt=stt, exchange=exchange, sebi=sebi, stamp=stamp, gst=gst)
    out = {k: round(v, 2) for k, v in parts.items()}
    out['total'] = round(sum(parts.values()), 2)
    out['turnover'] = round(turnover, 2)
    return out


def basket_charges(fills, rates=None):
    """Sum of order_charges over [dict(side, price, quantity, orders?)]; missing prices make the total None."""
    total = dict(brokerage=0.0, stt=0.0, exchange=0.0, sebi=0.0, stamp=0.0, gst=0.0, total=0.0, turnover=0.0)
    for f in fills:
        if f.get('price') is None or not f.get('quantity'):
            return None
        c = order_charges(f['side'], f['price'], f['quantity'], f.get('orders', 1), rates)
        for k in total:
            total[k] += c[k]
    return {k: round(v, 2) for k, v in total.items()}


def schedule(rates=None):
    r = rates or DEFAULT_RATES
    return dict(rates=r, checked=RATES_CHECKED, applies_to='PAPER and LIVE fills alike', items=[
        dict(key='brokerage', label='Brokerage', value='₹%g per executed order' % r['brokerage_per_order']),
        dict(key='stt', label='STT', value='%g%% of premium, sell side' % r['stt_sell_pct']),
        dict(key='exchange', label='Exchange transaction (NSE)', value='%g%% of premium' % r['exchange_pct']),
        dict(key='sebi', label='SEBI fee', value='₹%g per crore' % r['sebi_per_crore']),
        dict(key='stamp', label='Stamp duty', value='%g%% of premium, buy side' % r['stamp_buy_pct']),
        dict(key='gst', label='GST', value='%g%% on brokerage + exchange + SEBI' % r['gst_pct'])])
