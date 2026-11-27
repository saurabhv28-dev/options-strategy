"""Tests for the synthetic feed generator and PBS replay runner."""
import json, math, csv
from datetime import date, time, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

# Add project root to path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.synth.analyze_dumps import (
    next_thursday, trading_dte, dte_bucket, intraday_metrics, classify_regime
)
from backend.synth.feed_generator import (
    generate_spot_path, generate_premium_paths, generate_feed, load_analysis,
    learn_patterns, SECONDS_IN_SESSION, LOT_SIZE
)
from backend.synth.pbs_replay import load_feed, replay_feed, BREACH_CHECK_INTERVAL
from backend.pbs_engine import initial_boundaries, check_milestones, boundary_breach


# ---- analyze_dumps tests ----

class TestDTECalculation:
    def test_thursday_is_dte1(self):
        # Thursday = expiry day, DTE = 1 trading day (the day itself)
        assert trading_dte(date(2023, 6, 1)) == 1  # Thursday
        assert dte_bucket(1) == "DTE1"

    def test_wednesday_is_dte2(self):
        assert trading_dte(date(2023, 5, 31)) == 2  # Wednesday
        assert dte_bucket(2) == "DTE2"

    def test_tuesday_is_dte3(self):
        assert trading_dte(date(2023, 5, 30)) == 3
        assert dte_bucket(3) == "DTE3"

    def test_monday_is_dte4(self):
        assert trading_dte(date(2023, 5, 29)) == 4
        assert dte_bucket(4) == "DTE4"

    def test_friday_is_dte5(self):
        assert trading_dte(date(2023, 5, 26)) == 5
        assert dte_bucket(5) == "DTE5"

    def test_next_thursday(self):
        assert next_thursday(date(2023, 5, 26)) == date(2023, 6, 1)  # Friday -> next Thu
        assert next_thursday(date(2023, 6, 1)) == date(2023, 6, 1)   # Thursday stays


class TestIntradayMetrics:
    def test_requires_min_ticks(self):
        assert intraday_metrics([100] * 50) is None

    def test_basic_metrics(self):
        import random
        rng = random.Random(42)
        spots = [40000 + rng.gauss(0, 5) for _ in range(500)]
        m = intraday_metrics(spots)
        assert m is not None
        assert m["n_ticks"] == 500
        assert m["open_spot"] == spots[0]
        assert m["close_spot"] == spots[-1]
        assert m["high_spot"] == max(spots)
        assert m["low_spot"] == min(spots)
        assert 0 <= m["efficiency"] <= 1
        assert m["rv_annual"] > 0

    def test_trending_has_high_efficiency(self):
        spots = [40000 + i * 0.1 for i in range(1000)]
        m = intraday_metrics(spots)
        assert m["efficiency"] > 0.5


class TestRegimeClassification:
    def setup_method(self):
        self.thresholds = dict(
            rv_p25=0.14, rv_p50=0.16, rv_p75=0.18,
            eff_p25=0.004, eff_p50=0.007, eff_p75=0.012,
            sfr_p25=0.46, sfr_p50=0.49, sfr_p75=0.51,
        )

    def test_volatile(self):
        metrics = dict(rv_annual=0.25, efficiency=0.01, sign_flip_rate=0.5)
        assert classify_regime(metrics, self.thresholds) == "volatile"

    def test_calm(self):
        metrics = dict(rv_annual=0.10, efficiency=0.008, sign_flip_rate=0.48)
        assert classify_regime(metrics, self.thresholds) == "calm"

    def test_trending(self):
        metrics = dict(rv_annual=0.16, efficiency=0.02, sign_flip_rate=0.4)
        assert classify_regime(metrics, self.thresholds) == "trending"

    def test_whipsaw(self):
        metrics = dict(rv_annual=0.16, efficiency=0.002, sign_flip_rate=0.55)
        assert classify_regime(metrics, self.thresholds) == "whipsaw"


# ---- feed_generator tests ----

class TestSpotPath:
    def test_correct_length(self):
        import random
        rng = random.Random(42)
        pattern = dict(spot_level=40000, range_pct=1.0, efficiency=0.01, sign_flip_rate=0.5)
        spots = generate_spot_path(pattern, "calm", rng)
        assert len(spots) == SECONDS_IN_SESSION

    def test_starts_at_spot_level(self):
        import random
        rng = random.Random(42)
        pattern = dict(spot_level=40000, range_pct=1.0, efficiency=0.01, sign_flip_rate=0.5)
        spots = generate_spot_path(pattern, "calm", rng)
        assert spots[0] == 40000

    def test_calm_has_smaller_range_than_volatile(self):
        import random
        pattern = dict(spot_level=40000, range_pct=0.5, efficiency=0.005, sign_flip_rate=0.5)
        calm_spots = generate_spot_path(pattern, "calm", random.Random(42))
        pattern_v = dict(spot_level=40000, range_pct=1.5, efficiency=0.01, sign_flip_rate=0.5)
        vol_spots = generate_spot_path(pattern_v, "volatile", random.Random(42))
        calm_range = max(calm_spots) - min(calm_spots)
        vol_range = max(vol_spots) - min(vol_spots)
        assert calm_range < vol_range


class TestPremiumPaths:
    def test_correct_length(self):
        import random
        rng = random.Random(42)
        spots = [40000 + i * 0.01 for i in range(100)]
        pattern = dict(premium_level=300, decay_pct=5, spot_level=40000)
        calls, puts, strike = generate_premium_paths(spots, pattern, "DTE3", "calm", rng)
        assert len(calls) == 100
        assert len(puts) == 100

    def test_premiums_positive(self):
        import random
        rng = random.Random(42)
        spots = [40000 + rng.gauss(0, 2) for _ in range(1000)]
        pattern = dict(premium_level=300, decay_pct=5, spot_level=40000)
        calls, puts, strike = generate_premium_paths(spots, pattern, "DTE2", "calm", rng)
        assert all(c >= 0.05 for c in calls)
        assert all(p >= 0.05 for p in puts)

    def test_strike_rounded_to_100(self):
        import random
        rng = random.Random(42)
        spots = [40123.45] * 10
        pattern = dict(premium_level=300, decay_pct=5, spot_level=40123.45)
        _, _, strike = generate_premium_paths(spots, pattern, "DTE3", "calm", rng)
        assert strike == 40100


class TestFeedGeneration:
    def test_feed_has_correct_rows(self):
        import random
        pattern = dict(
            spot_level=40000, premium_level=300, decay_pct=5,
            range_pct=0.5, efficiency=0.005, sign_flip_rate=0.5,
            n_real_days=3, source="real"
        )
        rows = generate_feed("DTE3", "calm", pattern, 1, random.Random(42))
        assert len(rows) == SECONDS_IN_SESSION
        assert "timestamp" in rows[0]
        assert "spot" in rows[0]
        assert "call_ltp" in rows[0]
        assert "put_ltp" in rows[0]
        assert rows[0]["call_qty"] == LOT_SIZE


# ---- pbs_replay tests ----

class TestReplayFeed:
    def _make_feed_rows(self, n=100, spot0=40000, call0=150, put0=150, spot_drift=0):
        """Create a simple feed for testing."""
        rows = []
        for i in range(n):
            ts = datetime(2023, 6, 1, 9, 15 + i // 60, i % 60)
            spot = spot0 + i * spot_drift
            call_ltp = max(call0 - i * 0.01, 0.1)
            put_ltp = max(put0 - i * 0.01, 0.1)
            rows.append(dict(
                timestamp=ts,
                spot=spot,
                call_strike=round(spot0 / 100) * 100,
                call_ltp=call_ltp,
                call_qty=25,
                put_strike=round(spot0 / 100) * 100,
                put_ltp=put_ltp,
                put_qty=25,
                pnl=0,
                spot_change=spot - spot0,
            ))
        return rows

    def test_basic_replay_completes(self):
        rows = self._make_feed_rows()
        result = replay_feed(rows)
        assert result["status"] == "OK"
        assert result["exit_reason"] == "END_OF_FEED"

    def test_boundary_breach_exits(self):
        # Spot drifts up fast enough to breach upper boundary
        # With combined premium=300, distance=0.3*300=90, upper=spot0+90=40090
        rows = self._make_feed_rows(n=200, spot_drift=1.0)  # spot goes up 1pt/sec
        result = replay_feed(rows)
        assert result["status"] == "OK"
        assert result["exit_reason"] == "BOUNDARY_UPPER"

    def test_slippage_applied(self):
        rows = self._make_feed_rows(n=10)
        result = replay_feed(rows)
        assert result["pnl"]["slippage_total"] == 2.0  # 0.5 * 4

    def test_pnl_calculation(self):
        rows = self._make_feed_rows(n=10, call0=150, put0=150)
        result = replay_feed(rows)
        entry_credit = result["entry"]["credit"]
        exit_cost = result["exit"]["cost"]
        expected_pnl = entry_credit - exit_cost
        assert abs(result["pnl"]["points"] - expected_pnl) < 0.01

    def test_squareoff_at_1515(self):
        # Create rows spanning past 15:15
        rows = []
        for i in range(22500):
            sec = i
            h = 9 + (sec + 15 * 60) // 3600
            m = ((sec + 15 * 60) % 3600) // 60
            s = (sec + 15 * 60) % 60
            if h >= 16:
                break
            ts = datetime(2023, 6, 1, h, m, s)
            rows.append(dict(
                timestamp=ts, spot=40000, call_strike=40000,
                call_ltp=150, call_qty=25, put_strike=40000,
                put_ltp=150, put_qty=25, pnl=0, spot_change=0,
            ))
        result = replay_feed(rows)
        assert result["exit_reason"] == "SQUAREOFF_1515"

    def test_milestone_triggers(self):
        # premium decays enough to hit 10% milestone
        # entry credit ~299 (150+150-0.5-0.5), 10% = 30 pts
        # so we need current_premium to drop by 30 from 300
        rows = self._make_feed_rows(n=100, call0=150, put0=150)
        # Artificially make premiums drop fast
        for i, r in enumerate(rows):
            decay = i * 0.5
            r["call_ltp"] = max(150 - decay * 0.5, 0.1)
            r["put_ltp"] = max(150 - decay * 0.5, 0.1)
        result = replay_feed(rows)
        assert len(result["milestones"]) > 0 or result["pbs_final"]["stage"] != "INITIAL"


class TestPBSEngine:
    def test_initial_boundaries(self):
        state = initial_boundaries(40000, 300)
        assert state["entry_spot"] == 40000
        assert state["combined_premium"] == 300
        assert state["distance"] == 90  # 0.3 * 300
        assert state["lower"] == 40000 - 90
        assert state["upper"] == 40000 + 90

    def test_breach_detection(self):
        state = initial_boundaries(40000, 300)
        assert boundary_breach(state, 40000) is None
        assert boundary_breach(state, 39900) == "LOWER"
        assert boundary_breach(state, 40100) == "UPPER"

    def test_milestone_tightens(self):
        state = initial_boundaries(40000, 300)
        # 10% of 300 = 30 points profit needed
        new_state = check_milestones(state, 40000, 31)
        assert "10%" in new_state["milestones_hit"]
        assert new_state["distance"] < state["distance"]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
