"""Tests for the call-income ETF accumulator strategy."""
import math
from datetime import date, datetime, time, timezone
from unittest.mock import patch

import pytest

from backend.call_spread_engine import (
    should_skip, pick_strikes, leg_plan, spread_credit, max_loss_points,
    should_stop, preview, spread_pnl, fit_score, RULES, KEY,
)
from backend.etf_accumulator import (
    sweep_decision, buy_units, sell_units, holdings_summary, fifo_sell,
    xirr, etf_vs_sip, pledge_value, rough_historical_estimate, DEFAULTS,
)


# ------------------------------------------------------------------ call spread engine

class TestShouldSkip:
    def test_event_day(self):
        skip, reason = should_skip(None, None, True)
        assert skip and reason == 'EVENT_DAY'

    def test_strong_bullish(self):
        regime = dict(direction='BULLISH', conviction='HIGH')
        skip, reason = should_skip(regime, 0.3, False)
        assert skip and reason == 'STRONG_BULLISH_REGIME'

    def test_gap_up(self):
        skip, reason = should_skip(None, 1.5, False)
        assert skip and reason.startswith('GAP_UP')

    def test_normal_day(self):
        regime = dict(direction='SIDEWAYS', conviction='MODERATE')
        skip, reason = should_skip(regime, 0.2, False)
        assert not skip and reason is None

    def test_moderate_bullish_ok(self):
        regime = dict(direction='BULLISH', conviction='MODERATE')
        skip, _ = should_skip(regime, 0.2, False)
        assert not skip

    def test_no_regime_no_gap(self):
        skip, _ = should_skip(None, None, False)
        assert not skip


class TestPickStrikes:
    STRIKES = list(range(24000, 25600, 50))

    def test_basic(self):
        sell, buy = pick_strikes(24500, self.STRIKES)
        assert sell >= 24500 * 1.005  # at least 0.5% above
        assert buy == sell + 100       # wing width 100

    def test_no_strikes(self):
        sell, buy = pick_strikes(24500, [])
        assert sell is None and buy is None

    def test_top_of_chain(self):
        sell, buy = pick_strikes(25500, self.STRIKES)
        assert sell is None  # no room for the wing

    def test_custom_params(self):
        p = dict(RULES, sell_offset_pct=1.0, wing_width=200)
        sell, buy = pick_strikes(24000, self.STRIKES, p)
        assert sell >= 24240  # 1% above
        assert buy >= sell + 200


class TestLegPlan:
    def test_two_legs(self):
        plan = leg_plan(24600, 24700)
        assert len(plan) == 2
        assert plan[0] == ('SELL', 'CE', 24600)
        assert plan[1] == ('BUY', 'CE', 24700)


class TestSpreadMath:
    def test_credit(self):
        assert spread_credit(50, 20) == 30

    def test_credit_none(self):
        assert spread_credit(None, 20) is None

    def test_max_loss(self):
        assert max_loss_points(24600, 24700, 30) == 70

    def test_should_stop_yes(self):
        assert should_stop(70, 30)  # 70 >= 2 * 30

    def test_should_stop_no(self):
        assert not should_stop(50, 30)

    def test_pnl(self):
        pts, rs = spread_pnl(50, 20, 40, 15, 75)
        assert pts == 5
        assert rs == 5 * 75


class TestPreview:
    def test_ok(self):
        p = preview(24600, 24700, 50, 20, 75, 1)
        assert p['status'] == 'OK'
        assert p['credit_points'] == 30
        assert p['max_loss_points'] == 70
        assert p['breakeven'] == 24630
        assert p['width'] == 100

    def test_incomplete(self):
        p = preview(24600, 24700, None, 20, 75, 1)
        assert p['status'] == 'QUOTES_INCOMPLETE'


class TestFitScore:
    def test_all_available(self):
        regime = dict(direction='SIDEWAYS', conviction='MODERATE')
        score, label, factors = fit_score(15.0, regime, -0.2, dict(percentile_rank=60), False)
        assert score is not None and score > 50
        assert label in ('STRONG FIT', 'FAIR FIT')
        assert len(factors) == 5

    def test_missing_data(self):
        score, label, factors = fit_score(None, None, None, None, False)
        assert score is None  # only event factor available (weight 15 < 50%)

    def test_event_day_low_score(self):
        regime = dict(direction='SIDEWAYS', conviction='MODERATE')
        score, _, _ = fit_score(15.0, regime, 0.1, None, True)
        score2, _, _ = fit_score(15.0, regime, 0.1, None, False)
        assert score < score2  # event day should lower the score


# ------------------------------------------------------------------ ETF accumulator

class TestSweepDecision:
    def test_profit_buys_etf(self):
        action, amount, reserve = sweep_decision(500, 10000, 50000, 0)
        assert action == 'BUY_ETF'
        assert amount == 500
        assert reserve == 10000

    def test_loss_from_reserve(self):
        action, amount, reserve = sweep_decision(-300, 10000, 50000, 0)
        assert action == 'DRAW_RESERVE'
        assert amount == 0
        assert reserve == 9700

    def test_loss_sells_etf(self):
        action, amount, reserve = sweep_decision(-500, 100, 50000, 0)
        assert action == 'SELL_ETF'
        assert amount == 400  # shortfall
        assert reserve == 0

    def test_loss_capped_by_month(self):
        action, amount, reserve = sweep_decision(-10000, 0, 50000, 9.5)
        assert action == 'SELL_ETF'
        assert amount <= 250  # only 0.5% of 50000 left

    def test_zero_pnl(self):
        action, amount, reserve = sweep_decision(0, 10000, 50000, 0)
        assert action == 'NONE'


class TestBuySellUnits:
    def test_buy(self):
        units, cost = buy_units(5000, 250)
        assert units == 20
        assert cost == 5000

    def test_buy_fractional_floor(self):
        units, cost = buy_units(260, 250)
        assert units == 1
        assert cost == 250

    def test_sell(self):
        units, proceeds = sell_units(500, 250, 10)
        assert units == 2
        assert proceeds == 500

    def test_sell_capped(self):
        units, proceeds = sell_units(10000, 250, 3)
        assert units == 3
        assert proceeds == 750


class TestHoldings:
    def test_summary(self):
        lots = [dict(units=10, price_per_unit=240, at='2024-01-01'),
                dict(units=5, price_per_unit=260, at='2024-02-01')]
        s = holdings_summary(lots)
        assert s['total_units'] == 15
        assert s['avg_cost'] == round((10*240 + 5*260) / 15, 2)

    def test_empty(self):
        s = holdings_summary([])
        assert s['total_units'] == 0

    def test_fifo(self):
        lots = [dict(units=10, price_per_unit=240, at='2024-01-01'),
                dict(units=5, price_per_unit=260, at='2024-02-01')]
        consumed, remaining = fifo_sell(lots, 12)
        assert len(consumed) == 2
        assert consumed[0]['sold_units'] == 10
        assert consumed[1]['sold_units'] == 2
        assert len(remaining) == 1
        assert remaining[0]['units'] == 3


class TestXIRR:
    def test_simple(self):
        flows = [(date(2024, 1, 1), -10000), (date(2025, 1, 1), 11000)]
        rate = xirr(flows)
        assert rate is not None
        assert 9 < rate < 11  # ~10%

    def test_single_flow(self):
        assert xirr([(date(2024, 1, 1), -1000)]) is None


class TestPledge:
    def test_value(self):
        p = pledge_value(100, 250, 10)
        assert p['gross_value'] == 25000
        assert p['collateral_value'] == 22500


class TestVIXEstimate:
    def test_basic(self):
        data = [dict(date=date(2024, m, 15), vix=14 + m * 0.1) for m in range(1, 13)]
        est = rough_historical_estimate(data)
        assert len(est) == 12
        assert all(e['approximation'] for e in est)

    def test_empty(self):
        assert rough_historical_estimate([]) == []


class TestETFComparison:
    def test_basic(self):
        etf_cf = [(date(2024, 1, 1), -5000), (date(2024, 2, 1), -3000)]
        sip_cf = [(date(2024, 1, 1), -5000), (date(2024, 2, 1), -5000)]
        result = etf_vs_sip(etf_cf, sip_cf, 9000, 11000, date(2024, 6, 1))
        assert result['etf']['invested'] == 8000
        assert result['sip']['invested'] == 10000
        assert result['etf']['current_value'] == 9000
