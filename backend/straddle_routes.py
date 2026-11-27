"""M5 Straddle Adjustment API — read-only pattern detection and adjustment recommendations."""
from typing import Literal
from fastapi import Query
from backend.straddle_engine import ENGINE_VERSION, PATTERNS, detect_patterns, straddle_health, adjustment_summary

Index = Literal['NIFTY', 'BANKNIFTY']


def mount_straddle(app, premium, regime):
    @app.get('/api/v1/straddle/analysis')
    def analysis(index: Index = 'NIFTY') -> dict:
        from backend.market_calendar import IST
        from backend.market_data import iso
        m = premium.market
        with m.lock:
            now = m.clock()
        session_date = now.astimezone(IST).date()

        tracked = None
        with m.lock:
            infos = premium.tracked(index)
            for info in infos:
                if 'NEAREST_AFTER_TODAY' in info.get('roles', []) or 'NEAREST_LISTED' in info.get('roles', []):
                    tracked = info
                    break
            if not tracked and infos:
                tracked = infos[0]

        if not tracked:
            return dict(
                schema_version='1.0', engine_version=ENGINE_VERSION,
                index=index, session_date=str(session_date), server_time=iso(now),
                status='NO_TRACKED_EXPIRY', patterns=[], health={}, recommendation={},
            )

        expiry = tracked['expiry']
        trading_dte = tracked.get('trading_dte')
        anchor_info = premium.anchor_for((session_date, index, expiry))
        anchor_strike = anchor_info[0] if anchor_info else None

        rolling_rows = premium.rows(session_date, index, expiry, 'ROLLING_ATM')
        fixed_rows = premium.rows(session_date, index, expiry, 'FIXED_STRIKE')

        # Get latest M4 intraday assessment for regime context
        latest_regime = None
        try:
            with regime.lock:
                key = (index, 'INTRADAY_2_4H')
                a = regime.latest.get(key)
                if a:
                    latest_regime = dict(
                        direction=a.get('direction'),
                        conviction=a.get('conviction'),
                        scores=a.get('scores'),
                        volatility_level=a.get('volatility_level'),
                        volatility_trend=a.get('volatility_trend'),
                    )
        except (AttributeError, KeyError, TypeError):
            latest_regime = None

        patterns = detect_patterns(rolling_rows, fixed_rows, anchor_strike, trading_dte, latest_regime)
        health = straddle_health(rolling_rows, fixed_rows, anchor_strike)
        recommendation = adjustment_summary(patterns, health)

        return dict(
            schema_version='1.0', engine_version=ENGINE_VERSION,
            index=index, session_date=str(session_date), server_time=iso(now),
            expiry=expiry, trading_dte=trading_dte,
            anchor_strike=anchor_strike,
            status='OK',
            health=health,
            patterns=patterns,
            recommendation=recommendation,
            regime=latest_regime,
            method=dict(
                patterns_checked=len(PATTERNS),
                rolling_observations=len(rolling_rows),
                fixed_observations=len(fixed_rows),
                valid_rolling=len([r for r in rolling_rows if r.get('status') == 'VALID']),
                valid_fixed=len([r for r in fixed_rows if r.get('status') == 'VALID']),
            ),
        )

    @app.get('/api/v1/straddle/patterns')
    def patterns_reference() -> dict:
        from backend.straddle_engine import PATTERNS, ADJUSTMENTS
        return dict(
            schema_version='1.0', engine_version=ENGINE_VERSION,
            patterns=[dict(
                name=p,
                adjustment=ADJUSTMENTS.get(p, {}),
            ) for p in PATTERNS],
        )
