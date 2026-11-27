"""ETF accumulator: daily sweep of call-spread profits into NIFTYBEES (or chosen ETF).

After the market close each day, the net P&L from call-income spreads is computed:
  - Profit days: the net profit (after charges) buys ETF units at the closing NAV.
  - Loss days: the loss is covered from a cash reserve first. If the reserve is empty,
    ETF units are sold, capped at max_sell_pct of holdings per month.

The ledger tracks every ETF buy/sell with tax lots (FIFO). An XIRR calculation shows
the return of the accumulated ETF vs a hypothetical monthly SIP of the same total money.
"""
import math
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

ENGINE_VERSION = 'etf-acc-1.0'

DEFAULTS = dict(
    etf_symbol='NIFTYBEES',
    initial_reserve=10000.0,       # starting cash reserve
    max_sell_pct_per_month=10.0,   # cap on ETF liquidation per month (% of holdings value)
    sip_monthly_amount=5000.0,     # hypothetical SIP amount for comparison
    pledge_haircut_pct=10.0,       # margin collateral haircut
)


def sweep_decision(net_pnl, reserve, holdings_value, month_sold_pct, config=None):
    """Decide what to do with today's P&L.
    Returns (action, amount_rupees, reserve_after).
    action: BUY_ETF | DRAW_RESERVE | SELL_ETF | NONE
    """
    c = config or DEFAULTS
    max_sell = c.get('max_sell_pct_per_month', DEFAULTS['max_sell_pct_per_month'])

    if net_pnl > 0:
        return 'BUY_ETF', round(net_pnl, 2), round(reserve, 2)
    elif net_pnl < 0:
        loss = abs(net_pnl)
        if reserve >= loss:
            return 'DRAW_RESERVE', 0.0, round(reserve - loss, 2)
        shortfall = loss - reserve
        remaining_sell_capacity = max(0, (max_sell - month_sold_pct) / 100 * holdings_value)
        if remaining_sell_capacity <= 0:
            return 'DRAW_RESERVE', 0.0, round(max(0, reserve - loss), 2)
        sell_amount = min(shortfall, remaining_sell_capacity)
        new_reserve = max(0, reserve - (loss - sell_amount))
        return 'SELL_ETF', round(sell_amount, 2), round(new_reserve, 2)
    else:
        return 'NONE', 0.0, round(reserve, 2)


def buy_units(amount, price):
    """How many units to buy for the given rupees (fractional not allowed for ETFs on NSE)."""
    if price <= 0 or amount <= 0:
        return 0, 0.0
    units = int(amount / price)
    cost = round(units * price, 2)
    return units, cost


def sell_units(amount, price, holding_units):
    """How many units to sell to cover the amount (rounded up, capped at holdings)."""
    if price <= 0 or amount <= 0 or holding_units <= 0:
        return 0, 0.0
    units = min(holding_units, math.ceil(amount / price))
    proceeds = round(units * price, 2)
    return units, proceeds


def holdings_summary(lots):
    """Summarise tax lots into total units, average cost and total invested.
    lots: [dict(units, price_per_unit, at)]"""
    if not lots:
        return dict(total_units=0, avg_cost=0.0, total_invested=0.0)
    total_u = sum(l['units'] for l in lots)
    total_inv = sum(l['units'] * l['price_per_unit'] for l in lots)
    return dict(
        total_units=total_u,
        avg_cost=round(total_inv / total_u, 2) if total_u else 0.0,
        total_invested=round(total_inv, 2),
    )


def fifo_sell(lots, units_to_sell):
    """FIFO: consume oldest lots first. Returns (consumed, remaining_lots).
    consumed: [dict(units, price_per_unit, at, sold_units)]"""
    consumed, remaining = [], list(lots)
    left = units_to_sell
    while left > 0 and remaining:
        lot = remaining[0]
        take = min(lot['units'], left)
        consumed.append(dict(lot, sold_units=take))
        left -= take
        if take >= lot['units']:
            remaining.pop(0)
        else:
            remaining[0] = dict(lot, units=lot['units'] - take)
    return consumed, remaining


def xirr(cashflows, guess=0.1, max_iter=200, tol=1e-6):
    """Newton's method XIRR. cashflows: [(date, amount)] where outflows are negative.
    Returns annualised rate or None if it doesn't converge."""
    if len(cashflows) < 2:
        return None
    d0 = cashflows[0][0]
    days = [(d - d0).days / 365.25 for d, _ in cashflows]

    def npv(r):
        return sum(a / (1 + r) ** t for t, (_, a) in zip(days, cashflows))

    def dnpv(r):
        return sum(-t * a / (1 + r) ** (t + 1) for t, (_, a) in zip(days, cashflows))

    r = guess
    for _ in range(max_iter):
        f = npv(r)
        df = dnpv(r)
        if abs(df) < 1e-12:
            return None
        r_new = r - f / df
        if abs(r_new - r) < tol:
            return round(r_new * 100, 2)
        r = r_new
    return None


def etf_vs_sip(etf_cashflows, sip_cashflows, current_etf_value, current_sip_value, today):
    """Compare ETF accumulator vs SIP. Both cashflow lists are [(date, -amount)] for investments.
    Returns comparison dict."""
    etf_total_inv = sum(-a for _, a in etf_cashflows if a < 0)
    sip_total_inv = sum(-a for _, a in sip_cashflows if a < 0)

    etf_cf = list(etf_cashflows) + [(today, current_etf_value)]
    sip_cf = list(sip_cashflows) + [(today, current_sip_value)]

    etf_xirr = xirr(etf_cf) if len(etf_cf) >= 2 else None
    sip_xirr = xirr(sip_cf) if len(sip_cf) >= 2 else None

    return dict(
        etf=dict(
            invested=round(etf_total_inv, 2),
            current_value=round(current_etf_value, 2),
            gain=round(current_etf_value - etf_total_inv, 2),
            gain_pct=round((current_etf_value / etf_total_inv - 1) * 100, 2) if etf_total_inv > 0 else None,
            xirr_pct=etf_xirr,
        ),
        sip=dict(
            invested=round(sip_total_inv, 2),
            current_value=round(current_sip_value, 2),
            gain=round(current_sip_value - sip_total_inv, 2),
            gain_pct=round((current_sip_value / sip_total_inv - 1) * 100, 2) if sip_total_inv > 0 else None,
            xirr_pct=sip_xirr,
        ),
    )


def pledge_value(total_units, etf_price, haircut_pct=None):
    """ETF holdings as margin collateral after haircut."""
    h = haircut_pct if haircut_pct is not None else DEFAULTS['pledge_haircut_pct']
    gross = total_units * etf_price if etf_price else 0
    return dict(
        gross_value=round(gross, 2),
        haircut_pct=h,
        collateral_value=round(gross * (1 - h / 100), 2),
    )


def rough_historical_estimate(daily_vix, avg_credit_pct=0.3, win_rate=0.65, avg_loss_mult=1.5):
    """Approximate multi-year backtest from daily VIX. Returns list of monthly estimates.
    This is clearly labelled as a rough approximation, not a validated backtest.
    daily_vix: [dict(date, vix)] sorted by date.
    """
    if not daily_vix:
        return []

    months = {}
    for row in daily_vix:
        d = row['date'] if isinstance(row['date'], date) else date.fromisoformat(str(row['date']))
        key = (d.year, d.month)
        if key not in months:
            months[key] = []
        months[key].append(row['vix'])

    estimates = []
    for (year, month), vix_values in sorted(months.items()):
        avg_vix = sum(vix_values) / len(vix_values)
        trading_days = len(vix_values)
        credit_factor = avg_vix / 15.0
        est_credit = avg_credit_pct * credit_factor
        wins = int(trading_days * win_rate)
        losses = trading_days - wins
        monthly_pnl = (wins * est_credit) - (losses * est_credit * avg_loss_mult)
        estimates.append(dict(
            year=year, month=month, trading_days=trading_days,
            avg_vix=round(avg_vix, 2),
            est_monthly_pnl_pct=round(monthly_pnl, 4),
            est_win_days=wins, est_loss_days=losses,
            approximation=True,
            note='Rough estimate from daily VIX; not a validated backtest',
        ))
    return estimates
