"""Tests for the simple straddle point-tracker engine."""
import pytest
from backend.point_tracker import (
    PointTracker, PointTrackerConfig, EntryState, evaluate, Signal,
)

CFG = PointTrackerConfig(
    nifty_move_threshold=30,
    straddle_increase_threshold=10,
    cut_distance_min=50,
    profit_target_per_lot=1400,
    num_lots=1,
    lot_size=75,
)


# ── Pure evaluate() tests ──────────────────────────────────────────

def _entry(spot=24000, call=120, put=120):
    return EntryState(spot=spot, call_premium=call, put_premium=put,
                      timestamp='2026-11-26T09:15:00Z')


class TestHold:
    def test_no_movement(self):
        sig = evaluate(_entry(), 24000, 120, 120, CFG)
        assert sig.action == 'HOLD'
        assert sig.pnl_points == 0

    def test_small_nifty_move_below_threshold(self):
        sig = evaluate(_entry(), 24020, 117, 125, CFG)
        assert sig.action == 'HOLD'

    def test_straddle_increase_below_threshold(self):
        """NIFTY moved 60 pts but straddle only up 5 — no cut."""
        sig = evaluate(_entry(), 24060, 113, 132, CFG)
        assert sig.straddle_change == 5
        assert sig.action == 'HOLD'

    def test_distance_guard_blocks_cut(self):
        """Straddle up and NIFTY moved 35 pts, but only 35 from entry (< 50)."""
        sig = evaluate(_entry(), 24035, 110, 141, CFG)
        assert abs(sig.nifty_move) < CFG.cut_distance_min
        assert sig.action == 'HOLD'


class TestCutPut:
    def test_nifty_up_put_gaining(self):
        """Saurabh's example: NIFTY +55, call -5, put +16 → cut PUT."""
        sig = evaluate(_entry(), 24055, 115, 136, CFG)
        assert sig.action == 'CUT_PUT'
        assert sig.nifty_move == 55
        assert sig.straddle_change == 11

    def test_large_nifty_up_move(self):
        """NIFTY +100, call -20, put +35 → straddle +15 > 10, distance 100 > 50 → CUT_PUT."""
        sig = evaluate(_entry(), 24100, 100, 155, CFG)
        assert sig.action == 'CUT_PUT'


class TestCutCall:
    def test_nifty_down_call_gaining(self):
        """NIFTY drops 60, call goes up 18, put drops 5 → cut CALL."""
        sig = evaluate(_entry(), 23940, 138, 115, CFG)
        assert sig.action == 'CUT_CALL'
        assert sig.nifty_move == -60
        assert sig.call_change == 18
        assert sig.put_change == -5


class TestBookProfit:
    def test_profit_target_hit(self):
        """Entry straddle = 240, current = 210 → 30 pts × 75 = ₹2,250 > ₹1,400."""
        sig = evaluate(_entry(), 24010, 105, 105, CFG)
        assert sig.action == 'BOOK_PROFIT'
        assert sig.pnl_rupees == 2250.0

    def test_profit_above_target(self):
        sig = evaluate(_entry(), 24010, 100, 100, CFG)
        assert sig.action == 'BOOK_PROFIT'
        assert sig.pnl_rupees == 3000

    def test_profit_takes_priority_over_cut(self):
        """Even if cut conditions are met, profit booking wins."""
        sig = evaluate(_entry(), 24060, 90, 110, CFG)
        assert sig.pnl_rupees >= CFG.profit_target_per_lot * CFG.num_lots
        assert sig.action == 'BOOK_PROFIT'


# ── Stateful PointTracker tests ────────────────────────────────────

class TestTracker:
    def test_lifecycle(self):
        t = PointTracker(cfg=CFG)
        assert not t.entry

        t.set_entry(24000, 120, 120)
        assert t.entry.spot == 24000

        sig = t.tick(24000, 120, 120)
        assert sig.action == 'HOLD'
        assert len(t.signals) == 1

        sig = t.tick(24055, 115, 136)
        assert sig.action == 'CUT_PUT'
        assert len(t.signals) == 2

    def test_reset_clears_state(self):
        t = PointTracker(cfg=CFG)
        t.set_entry(24000, 120, 120)
        t.tick(24000, 120, 120)
        t.reset()
        assert t.entry is None
        assert t.signals == []

    def test_tick_without_entry_raises(self):
        t = PointTracker(cfg=CFG)
        with pytest.raises(ValueError, match='No entry set'):
            t.tick(24000, 120, 120)

    def test_status_dict(self):
        t = PointTracker(cfg=CFG)
        s = t.status()
        assert s['engine_version'] == 'point-tracker-1.1'
        assert s['has_entry'] is False
        assert s['config']['nifty_move_threshold'] == 30


class TestConfigTuning:
    def test_tighter_thresholds(self):
        """With smaller thresholds, cuts trigger earlier."""
        tight = PointTrackerConfig(
            nifty_move_threshold=15,
            straddle_increase_threshold=5,
            cut_distance_min=20,
            profit_target_per_lot=1500,
            lot_size=75,
        )
        sig = evaluate(_entry(), 24025, 117, 130, tight)
        assert sig.action == 'CUT_PUT'

    def test_wider_thresholds_hold(self):
        """With larger thresholds, the same move doesn't trigger."""
        wide = PointTrackerConfig(
            nifty_move_threshold=100,
            straddle_increase_threshold=50,
            cut_distance_min=100,
            profit_target_per_lot=5000,
            lot_size=75,
        )
        sig = evaluate(_entry(), 24055, 115, 136, wide)
        assert sig.action == 'HOLD'


class TestEdgeCases:
    def test_negative_nifty_move_with_distance_met(self):
        """NIFTY drops 70 pts — abs(70) > 50 distance guard."""
        sig = evaluate(_entry(), 23930, 140, 112, CFG)
        assert sig.action == 'CUT_CALL'

    def test_exactly_at_thresholds(self):
        """NIFTY move = 50, straddle change = 10 — both at boundary."""
        entry = _entry(spot=24000, call=120, put=120)
        sig = evaluate(entry, 24050, 115, 135, CFG)
        assert sig.straddle_change == 10
        assert abs(sig.nifty_move) == 50
        assert sig.action == 'CUT_PUT'

    def test_both_legs_increase(self):
        """Both legs up (vol expansion) — still cuts the bigger gainer."""
        sig = evaluate(_entry(), 24060, 125, 140, CFG)
        assert sig.straddle_change == 25
        assert sig.action == 'CUT_PUT'

    def test_straddle_decreases_no_cut(self):
        """Straddle shrinks (seller winning) — no cut even with NIFTY move."""
        sig = evaluate(_entry(), 24080, 108, 118, CFG)
        assert sig.straddle_change == -14
        assert sig.action == 'HOLD'


class TestReEntry:
    def test_re_add_put_when_nifty_returns(self):
        """Cut PUT, then NIFTY comes back to entry — re-add PUT."""
        sig = evaluate(_entry(), 24005, 118, 122, CFG, cut_leg='PE')
        assert sig.action == 'RE_ADD_PUT'

    def test_re_add_call_when_nifty_returns(self):
        """Cut CALL, then NIFTY comes back — re-add CALL."""
        sig = evaluate(_entry(), 23995, 122, 118, CFG, cut_leg='CE')
        assert sig.action == 'RE_ADD_CALL'

    def test_no_re_add_when_still_far(self):
        """NIFTY still 50 pts away — no re-add even with cut_leg set."""
        sig = evaluate(_entry(), 24050, 115, 135, CFG, cut_leg='PE')
        assert sig.action != 'RE_ADD_PUT'

    def test_no_re_add_without_cut(self):
        """No leg was cut — no re-add signal even at entry spot."""
        sig = evaluate(_entry(), 24005, 118, 122, CFG, cut_leg=None)
        assert sig.action == 'HOLD'

    def test_profit_beats_re_add(self):
        """Profit target met while also near entry — profit wins."""
        sig = evaluate(_entry(), 24005, 100, 100, CFG, cut_leg='PE')
        assert sig.action == 'BOOK_PROFIT'

    def test_tracker_lifecycle_cut_then_re_add(self):
        """Full stateful flow: entry → cut → re-add."""
        t = PointTracker(cfg=CFG)
        t.set_entry(24000, 120, 120)

        sig = t.tick(24055, 115, 136)
        assert sig.action == 'CUT_PUT'
        assert t.cut_leg == 'PE'

        sig = t.tick(24005, 119, 121)
        assert sig.action == 'RE_ADD_PUT'
        assert t.cut_leg is None

        sig = t.tick(24005, 119, 121)
        assert sig.action == 'HOLD'

    def test_re_entry_band_configurable(self):
        """Wider band triggers re-add from further away."""
        wide = PointTrackerConfig(re_entry_band=25)
        sig = evaluate(_entry(), 24020, 118, 122, wide, cut_leg='PE')
        assert sig.action == 'RE_ADD_PUT'

        narrow = PointTrackerConfig(re_entry_band=5)
        sig = evaluate(_entry(), 24020, 118, 122, narrow, cut_leg='PE')
        assert sig.action == 'HOLD'


class TestMultiLot:
    def test_two_lots_scales_target(self):
        """2 lots × ₹1,400 = ₹2,800 target."""
        cfg2 = PointTrackerConfig(profit_target_per_lot=1400, num_lots=2, lot_size=75)
        # pnl = 20 * 75 = 1500 < 2800 → HOLD
        sig = evaluate(_entry(), 24010, 110, 110, cfg2)
        assert sig.action == 'HOLD'
        assert sig.pnl_rupees == 1500

    def test_two_lots_books_when_hit(self):
        """2 lots: need ₹2,800. pnl = 40*75 = 3000 > 2800 → BOOK."""
        cfg2 = PointTrackerConfig(profit_target_per_lot=1400, num_lots=2, lot_size=75)
        sig = evaluate(_entry(), 24010, 100, 100, cfg2)
        assert sig.action == 'BOOK_PROFIT'
        assert sig.pnl_rupees == 3000
