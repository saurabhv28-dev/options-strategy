"""M3 read-only premium intelligence API. GET only: no broker, order or storage mutation routes."""
from datetime import date
from typing import Literal
from fastapi import Query
from pydantic import BaseModel, ConfigDict

Index = Literal['NIFTY', 'BANKNIFTY']
Window = Literal['5Y', '1Y', '3M', '4W']
Family = Literal['all_nearest', 'weekly', 'monthly']
Metric = Literal['ce_pct_spot', 'pe_pct_spot', 'straddle_pct_spot']


class Model(BaseModel):
    # Documented fields are typed; additional diagnostic fields pass through unchanged.
    model_config = ConfigDict(extra='allow')


class PremiumLeg(Model):
    instrument_token: int | None = None
    instrument_uid: str | None = None
    tradingsymbol: str | None = None
    ltp: float | None = None
    bid: float | None = None
    ask: float | None = None
    exchange_ts: str | None = None
    received_at: str | None = None
    last_trade_ts: str | None = None
    status: str
    age_seconds: float | None = None


class PremiumObservation(Model):
    index: Index
    expiry: str
    expiry_family: str | None = None
    trading_dte: int | None = None
    basis: Literal['ROLLING_ATM', 'FIXED_STRIKE']
    strike: float | None = None
    status: Literal['VALID', 'INVALID']
    reasons: list[str]
    warnings: list[str]
    sampled_at: str
    spot: float | None = None
    spot_status: str
    spot_exchange_ts: str | None = None
    atm_distance_points: float | None = None
    quote_skew_seconds: float | None = None
    ce: PremiumLeg
    pe: PremiumLeg
    straddle_points: float | None = None
    ce_pct_spot: float | None = None
    pe_pct_spot: float | None = None
    straddle_pct_spot: float | None = None


class MinuteRow(Model):
    minute: str
    sampled_at: str
    basis: Literal['ROLLING_ATM', 'FIXED_STRIKE']
    expiry_family: str | None = None
    trading_dte: int | None = None
    strike: float | None = None
    spot: float | None = None
    ce_ltp: float | None = None
    pe_ltp: float | None = None
    straddle_points: float | None = None
    ce_pct_spot: float | None = None
    pe_pct_spot: float | None = None
    straddle_pct_spot: float | None = None
    quote_skew_seconds: float | None = None
    status: Literal['VALID', 'INVALID']
    reasons: list[str]
    warnings: list[str]


class ComparisonCell(Model):
    window: Window
    family: Family
    metric: Metric
    trading_dte: int
    current_pct: float
    status: Literal['AVAILABLE', 'DEVIATION_ONLY', 'SUPPRESSED', 'MISSING_BENCHMARK']
    n_valid: int | None = None
    unique_cycles: int | None = None
    earliest: str | None = None
    latest: str | None = None
    mean: float | None = None
    median: float | None = None
    stddev: float | None = None
    minimum: float | None = None
    maximum: float | None = None
    p10: float | None = None
    p25: float | None = None
    p50: float | None = None
    p75: float | None = None
    p90: float | None = None
    p95: float | None = None
    quality: str | None = None
    coverage_quality: str | None = None
    deviation_from_mean_pct: float | None = None
    difference_from_mean_pp: float | None = None
    deviation_from_median_pct: float | None = None
    percentile_rank: float | None = None
    percentile_bracket: str | None = None
    range_position: str | None = None
    suppressed_reasons: list[str] = []
    reconciliation: str | None = None


class Comparison(Model):
    series: Literal['ROLLING_ATM']
    status: Literal['INDICATIVE_INTRADAY_VS_EOD', 'NOT_COMPARABLE', 'UNAVAILABLE']
    reason: str | None = None
    observation_basis: str
    benchmark_basis: str
    label: str
    comparability: str
    comparability_text: str
    source: Literal['LIVE', 'LAST_RECORDED']
    observed_at: str | None = None
    families: list[str]
    cells: list[ComparisonCell]
    benchmark_version: str | None = None
    as_of: str | None = None
    algorithm_version: str | None = None
    reconciliation: str | None = None


class SeriesMetrics(Model):
    basis: Literal['ROLLING_ATM', 'FIXED_STRIKE']
    status: Literal['OK', 'NO_VALID_OBSERVATIONS']
    coverage: dict


class ExpiryPremium(Model):
    expiry: str
    expiry_family: str | None = None
    trading_dte: int | None = None
    calendar_status: str | None = None
    roles: list[str]
    comparability: str
    anchor: dict | None = None
    rolling: PremiumObservation
    fixed: PremiumObservation
    last_valid: dict
    comparison: Comparison
    intraday: dict[str, SeriesMetrics]


class PremiumOverview(Model):
    schema_version: str
    engine_version: str
    index: Index
    session_date: str
    server_time: str
    feed: dict
    default_expiry: str | None = None
    expiries: list[ExpiryPremium]
    history: dict
    recorder: dict
    method: dict


class IntradaySeries(Model):
    basis: Literal['ROLLING_ATM', 'FIXED_STRIKE']
    rows: list[MinuteRow]
    metrics: SeriesMetrics


class IntradayResponse(Model):
    schema_version: str
    index: Index
    session_date: str
    expiry: str | None = None
    status: str
    anchor: dict | None = None
    series: list[IntradaySeries]


class DistributionPoint(Model):
    trade_date: str
    expiry_date: str
    family: str
    value: float


class DistributionResponse(Model):
    schema_version: str = '1.0'
    index: Index
    status: Literal['HISTORICAL', 'NOT_AVAILABLE']
    reason: str | None = None
    window: Window
    trading_dte: int
    family: Family
    metric: Metric
    unit: str = 'pct_spot'
    benchmark_version: str | None = None
    as_of: str | None = None
    stats: dict | None = None
    reconciled: bool | None = None
    mismatches: list[str] = []
    observations: list[DistributionPoint] = []


class ReconciliationResponse(Model):
    status: str
    benchmark_version: str | None = None
    as_of: str | None = None
    keys: int = 0
    matched: int = 0
    validated_pairs: int = 0
    failed: list[dict] = []


def mount_premiums(app, engine):
    @app.get('/api/v1/premiums/overview', response_model=PremiumOverview)
    def overview(index: Index = 'NIFTY'):
        return engine.overview(index)

    @app.get('/api/v1/premiums/intraday', response_model=IntradayResponse)
    def intraday(index: Index = 'NIFTY', expiry: date | None = None, session_date: date | None = None):
        return engine.intraday(index, str(expiry) if expiry else None, session_date)

    @app.get('/api/v1/premiums/distribution', response_model=DistributionResponse)
    def distribution(index: Index = 'NIFTY', window: Window = '5Y', dte: int = Query(..., ge=1, le=5),
                     family: Family = 'all_nearest', metric: Metric = 'straddle_pct_spot'):
        base = dict(index=index, window=window, trading_dte=dte, family=family, metric=metric, status='NOT_AVAILABLE')
        if index != 'NIFTY':
            return dict(base, reason='BANK NIFTY history has not been validated.')
        snapshot = engine.history.current()
        if snapshot is None:
            return dict(base, reason=engine.history.error or 'NO_HISTORICAL_SNAPSHOT')
        found = snapshot.distribution(window, dte, family, metric)
        if found is None:
            return dict(base, reason='MISSING_BENCHMARK')
        return dict(base, status='HISTORICAL', benchmark_version=snapshot.version_id, as_of=str(snapshot.as_of), **found)

    @app.get('/api/v1/premiums/strikes')
    def strikes(index: Index = 'NIFTY', expiry: date = Query(...)):
        return engine.available_strikes(index, str(expiry))

    @app.get('/api/v1/premiums/strike_observation')
    def strike_observation(index: Index = 'NIFTY', expiry: date = Query(...), strike: float = Query(..., gt=0)):
        return engine.observe_at_strike(index, str(expiry), strike)

    @app.get('/api/v1/premiums/strike_intraday')
    def strike_intraday(index: Index = 'NIFTY', expiry: date = Query(...), strike: float = Query(..., gt=0)):
        """Per-minute straddle data for a user-selected strike, reconstructed from feed recorder bars."""
        recorder = getattr(app.state, 'feed', None)
        if recorder is None or recorder.db is None:
            return dict(index=index, expiry=str(expiry), strike=strike, status='UNAVAILABLE', reason='Feed recorder not available', rows=[])
        m = engine.market
        with m.lock:
            now = m.clock()
            spot_token = m.spots.get(index)
        from backend.market_calendar import IST as _IST
        session_date = now.astimezone(_IST).date()
        from backend.feed_storage import feed_bars as fb, feed_instruments as fi
        import sqlalchemy as sqa
        ce_i = fi.alias('ce_i')
        pe_i = fi.alias('pe_i')
        ce_b = fb.alias('ce_b')
        pe_b = fb.alias('pe_b')
        spot_b = fb.alias('spot_b')
        q = (sqa.select(
                ce_b.c.minute,
                spot_b.c.close.label('spot'),
                ce_b.c.close.label('ce_ltp'),
                pe_b.c.close.label('pe_ltp'),
                ce_b.c.bid.label('ce_bid'),
                ce_b.c.ask.label('ce_ask'),
                pe_b.c.bid.label('pe_bid'),
                pe_b.c.ask.label('pe_ask'),
            )
            .select_from(
                ce_b.join(ce_i, sqa.and_(ce_i.c.session_date == ce_b.c.session_date, ce_i.c.instrument_token == ce_b.c.instrument_token))
                .join(pe_b, sqa.and_(pe_b.c.session_date == ce_b.c.session_date, pe_b.c.minute == ce_b.c.minute))
                .join(pe_i, sqa.and_(pe_i.c.session_date == pe_b.c.session_date, pe_i.c.instrument_token == pe_b.c.instrument_token))
                .join(spot_b, sqa.and_(spot_b.c.session_date == ce_b.c.session_date, spot_b.c.minute == ce_b.c.minute, spot_b.c.instrument_token == spot_token))
            )
            .where(
                ce_b.c.session_date == session_date,
                ce_i.c.name == index, ce_i.c.expiry == expiry, ce_i.c.strike == strike, ce_i.c.kind == 'CE',
                pe_i.c.name == index, pe_i.c.expiry == expiry, pe_i.c.strike == strike, pe_i.c.kind == 'PE',
            )
            .order_by(ce_b.c.minute)
        )
        from decimal import Decimal
        def n(v):
            return None if v is None else float(v)
        try:
            with recorder.db.connect() as con:
                result = con.execute(q).all()
        except Exception:
            return dict(index=index, expiry=str(expiry), strike=strike, status='ERROR', reason='Query failed', rows=[])
        from backend.market_data import iso
        from backend.premium_engine import stamp_utc
        rows = []
        for r in result:
            spot = n(r.spot)
            ce = n(r.ce_ltp)
            pe = n(r.pe_ltp)
            if spot and ce and pe and spot > 0:
                straddle = ce + pe
                rows.append(dict(
                    minute=iso(stamp_utc(r.minute)),
                    strike=strike, spot=round(spot, 2),
                    ce_ltp=round(ce, 2), pe_ltp=round(pe, 2),
                    straddle_points=round(straddle, 2),
                    ce_pct_spot=round(100 * ce / spot, 6),
                    pe_pct_spot=round(100 * pe / spot, 6),
                    straddle_pct_spot=round(100 * straddle / spot, 6),
                    status='VALID', reasons=[]
                ))
            else:
                rows.append(dict(
                    minute=iso(stamp_utc(r.minute)),
                    strike=strike, spot=n(spot),
                    ce_ltp=n(ce), pe_ltp=n(pe),
                    straddle_points=None, ce_pct_spot=None, pe_pct_spot=None, straddle_pct_spot=None,
                    status='INVALID', reasons=['MISSING_DATA']
                ))
        return dict(index=index, expiry=str(expiry), strike=strike, status='OK' if rows else 'NO_DATA', rows=rows)

    @app.get('/api/v1/premiums/reconciliation', response_model=ReconciliationResponse)
    def reconciliation():
        snapshot = engine.history.current()
        if snapshot is None:
            return dict(status='NOT_AVAILABLE', reason=engine.history.error or 'NO_HISTORICAL_SNAPSHOT')
        return snapshot.reconciliation()

    @app.get('/api/v1/premiums/sessions')
    def sessions(index: Index = 'NIFTY', limit: int = Query(30, ge=1, le=200)) -> dict:
        return dict(index=index, sessions=engine.sessions(index, limit))
