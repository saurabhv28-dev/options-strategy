"""API routes for the simple straddle point-tracker."""
from typing import Optional
from fastapi import HTTPException
from pydantic import BaseModel
from backend.point_tracker import PointTracker, PointTrackerConfig, ENGINE_VERSION


class EntryRequest(BaseModel):
    spot: float
    call_premium: float
    put_premium: float


class TickRequest(BaseModel):
    spot: float
    call_premium: float
    put_premium: float


class ConfigUpdate(BaseModel):
    nifty_move_threshold: Optional[float] = None
    straddle_increase_threshold: Optional[float] = None
    cut_distance_min: Optional[float] = None
    profit_target_per_lot: Optional[float] = None
    num_lots: Optional[int] = None
    lot_size: Optional[int] = None
    re_entry_band: Optional[float] = None


def mount_point_tracker(app):
    tracker = PointTracker()

    @app.get('/api/v1/point-tracker/status')
    def pt_status() -> dict:
        return {'schema_version': '1.0', **tracker.status()}

    @app.post('/api/v1/point-tracker/entry')
    def pt_set_entry(req: EntryRequest) -> dict:
        tracker.set_entry(req.spot, req.call_premium, req.put_premium)
        return {'schema_version': '1.0', 'status': 'ENTRY_SET', **tracker.status()}

    @app.post('/api/v1/point-tracker/tick')
    def pt_tick(req: TickRequest) -> dict:
        if not tracker.entry:
            raise HTTPException(400, 'No entry set — POST /api/v1/point-tracker/entry first')
        sig = tracker.tick(req.spot, req.call_premium, req.put_premium)
        return {
            'schema_version': '1.0',
            'signal': {
                'action': sig.action,
                'reason': sig.reason,
                'nifty_move': sig.nifty_move,
                'call_change': sig.call_change,
                'put_change': sig.put_change,
                'straddle_change': sig.straddle_change,
                'pnl_points': sig.pnl_points,
                'pnl_rupees': sig.pnl_rupees,
            },
            'entry': {
                'spot': tracker.entry.spot,
                'call_premium': tracker.entry.call_premium,
                'put_premium': tracker.entry.put_premium,
                'straddle_premium': tracker.entry.straddle_premium,
            },
            'current': {
                'spot': req.spot,
                'call_premium': req.call_premium,
                'put_premium': req.put_premium,
                'straddle_premium': req.call_premium + req.put_premium,
            },
        }

    @app.put('/api/v1/point-tracker/config')
    def pt_update_config(req: ConfigUpdate) -> dict:
        if req.nifty_move_threshold is not None:
            tracker.cfg.nifty_move_threshold = req.nifty_move_threshold
        if req.straddle_increase_threshold is not None:
            tracker.cfg.straddle_increase_threshold = req.straddle_increase_threshold
        if req.cut_distance_min is not None:
            tracker.cfg.cut_distance_min = req.cut_distance_min
        if req.profit_target_per_lot is not None:
            tracker.cfg.profit_target_per_lot = req.profit_target_per_lot
        if req.num_lots is not None:
            tracker.cfg.num_lots = req.num_lots
        if req.lot_size is not None:
            tracker.cfg.lot_size = req.lot_size
        if req.re_entry_band is not None:
            tracker.cfg.re_entry_band = req.re_entry_band
        return {'schema_version': '1.0', 'status': 'CONFIG_UPDATED', **tracker.status()}

    @app.post('/api/v1/point-tracker/reset')
    def pt_reset() -> dict:
        tracker.reset()
        return {'schema_version': '1.0', 'status': 'RESET', **tracker.status()}

    @app.get('/api/v1/point-tracker/signals')
    def pt_signals() -> dict:
        return {
            'schema_version': '1.0',
            'engine_version': ENGINE_VERSION,
            'count': len(tracker.signals),
            'signals': tracker.signals,
        }
