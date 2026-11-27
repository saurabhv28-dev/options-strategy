"""Simple straddle point-tracker — tracks premium changes vs NIFTY movement.

Rules:
  CUT leg when: NIFTY moves >= nifty_move_threshold points from entry
                AND straddle net premium increased >= straddle_increase_threshold points
                AND spot is >= cut_distance_min points from entry spot.
                The leg to cut is the one that GAINED premium (the losing side for a seller).

  RE-ADD leg when: a leg was previously cut AND NIFTY returns within
                   re_entry_band points of the entry spot.

  BOOK PROFIT when: total position P&L >= profit_target_per_lot × num_lots.

  All thresholds are configurable via PointTrackerConfig.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

ENGINE_VERSION = 'point-tracker-1.1'


@dataclass
class PointTrackerConfig:
    nifty_move_threshold: float = 30.0
    straddle_increase_threshold: float = 10.0
    cut_distance_min: float = 50.0
    profit_target_per_lot: float = 1400.0
    num_lots: int = 1
    lot_size: int = 75
    re_entry_band: float = 10.0


@dataclass
class EntryState:
    spot: float
    call_premium: float
    put_premium: float
    timestamp: str
    straddle_premium: float = field(init=False)

    def __post_init__(self):
        self.straddle_premium = self.call_premium + self.put_premium


@dataclass
class Signal:
    action: str          # 'CUT_CALL', 'CUT_PUT', 'RE_ADD_CALL', 'RE_ADD_PUT', 'BOOK_PROFIT', 'HOLD'
    reason: str
    nifty_move: float
    call_change: float
    put_change: float
    straddle_change: float
    pnl_points: float
    pnl_rupees: float


def evaluate(entry: EntryState, spot: float, call_premium: float,
             put_premium: float, cfg: PointTrackerConfig,
             cut_leg: Optional[str] = None) -> Signal:
    """Core evaluation — pure function, no side effects."""
    nifty_move = spot - entry.spot
    call_change = call_premium - entry.call_premium
    put_change = put_premium - entry.put_premium
    straddle_change = call_change + put_change
    # P&L for a straddle seller: collected entry premium minus current premium
    pnl_points = entry.straddle_premium - (call_premium + put_premium)
    pnl_rupees = pnl_points * cfg.lot_size

    def _sig(action, reason):
        return Signal(
            action=action, reason=reason,
            nifty_move=nifty_move, call_change=call_change,
            put_change=put_change, straddle_change=straddle_change,
            pnl_points=pnl_points, pnl_rupees=pnl_rupees,
        )

    effective_target = cfg.profit_target_per_lot * cfg.num_lots

    # Rule 1: profit booking — close everything
    if pnl_rupees >= effective_target:
        return _sig('BOOK_PROFIT',
                     f'P&L ₹{pnl_rupees:,.0f} hit target ₹{effective_target:,.0f} '
                     f'({cfg.num_lots} lot × ₹{cfg.profit_target_per_lot:,.0f})')

    # Rule 2: re-add a previously cut leg when NIFTY returns near entry
    if cut_leg and abs(nifty_move) <= cfg.re_entry_band:
        action = 'RE_ADD_PUT' if cut_leg == 'PE' else 'RE_ADD_CALL'
        return _sig(action,
                     f'NIFTY back within {cfg.re_entry_band:.0f} pts of entry '
                     f'(move {nifty_move:+.0f}), re-add {cut_leg}')

    # Rule 3: cut the losing leg
    abs_nifty_move = abs(nifty_move)
    distance_from_entry = abs_nifty_move

    if (abs_nifty_move >= cfg.nifty_move_threshold
            and straddle_change >= cfg.straddle_increase_threshold
            and distance_from_entry >= cfg.cut_distance_min):

        # The leg that GAINED premium is the one to cut (seller is losing on it)
        if put_change > call_change:
            leg = 'CUT_PUT'
            reason = (f'NIFTY moved {nifty_move:+.0f} pts, '
                      f'put up {put_change:+.1f} vs call {call_change:+.1f}, '
                      f'straddle net +{straddle_change:.1f}')
        else:
            leg = 'CUT_CALL'
            reason = (f'NIFTY moved {nifty_move:+.0f} pts, '
                      f'call up {call_change:+.1f} vs put {put_change:+.1f}, '
                      f'straddle net +{straddle_change:.1f}')

        return _sig(leg, reason)

    # No action needed
    return _sig('HOLD', 'No trigger met')


class PointTracker:
    """Stateful tracker — holds entry state, evaluates on each tick."""

    def __init__(self, cfg: Optional[PointTrackerConfig] = None):
        self.cfg = cfg or PointTrackerConfig()
        self.entry: Optional[EntryState] = None
        self.signals: list[dict] = []
        self.cut_leg: Optional[str] = None  # 'CE' or 'PE' once cut

    def set_entry(self, spot: float, call_premium: float, put_premium: float):
        self.entry = EntryState(
            spot=spot, call_premium=call_premium, put_premium=put_premium,
            timestamp=datetime.now(timezone.utc).isoformat(),
        )
        self.signals = []
        self.cut_leg = None

    def tick(self, spot: float, call_premium: float, put_premium: float) -> Signal:
        if not self.entry:
            raise ValueError('No entry set — call set_entry first')

        sig = evaluate(self.entry, spot, call_premium, put_premium, self.cfg,
                       cut_leg=self.cut_leg)
        if sig.action == 'CUT_PUT':
            self.cut_leg = 'PE'
        elif sig.action == 'CUT_CALL':
            self.cut_leg = 'CE'
        elif sig.action in ('RE_ADD_PUT', 'RE_ADD_CALL'):
            self.cut_leg = None
        self.signals.append({
            'action': sig.action, 'reason': sig.reason,
            'nifty_move': sig.nifty_move,
            'straddle_change': sig.straddle_change,
            'pnl_rupees': sig.pnl_rupees,
            'timestamp': datetime.now(timezone.utc).isoformat(),
        })
        return sig

    def status(self) -> dict:
        return {
            'engine_version': ENGINE_VERSION,
            'has_entry': self.entry is not None,
            'entry': {
                'spot': self.entry.spot,
                'call_premium': self.entry.call_premium,
                'put_premium': self.entry.put_premium,
                'straddle_premium': self.entry.straddle_premium,
                'timestamp': self.entry.timestamp,
            } if self.entry else None,
            'cut_leg': self.cut_leg,
            'signal_count': len(self.signals),
            'last_signal': self.signals[-1] if self.signals else None,
            'config': {
                'nifty_move_threshold': self.cfg.nifty_move_threshold,
                'straddle_increase_threshold': self.cfg.straddle_increase_threshold,
                'cut_distance_min': self.cfg.cut_distance_min,
                'profit_target_per_lot': self.cfg.profit_target_per_lot,
                'num_lots': self.cfg.num_lots,
                'lot_size': self.cfg.lot_size,
                're_entry_band': self.cfg.re_entry_band,
            },
        }

    def reset(self):
        self.entry = None
        self.signals = []
        self.cut_leg = None
