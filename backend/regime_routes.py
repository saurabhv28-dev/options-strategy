"""M4 read-only market regime API. GET only: no broker, order, strategy or storage mutation routes."""
import csv
import io
from typing import Literal
from fastapi import HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

Index = Literal['NIFTY', 'BANKNIFTY']
Horizon = Literal['INTRADAY_2_4H', 'NEXT_SESSION', 'MULTI_SESSION_3_5']
Mode = Literal['LIVE', 'BACKTEST', 'REPLAY']


class Model(BaseModel):
    model_config = ConfigDict(extra='allow')


class EvidenceVotes(Model):
    weight: float
    votes: dict[str, float] | None = None


class EvidenceItem(Model):
    key: str
    category: str
    label: str
    status: Literal['AVAILABLE', 'NOT_AVAILABLE']
    reason: str | None = None
    display: str | None = None
    source: str | None = None
    reliability: str
    as_of: str | None = None
    explanation: str
    historically_validated: bool
    direction: EvidenceVotes
    volatility: EvidenceVotes
    level_percentile: float | None = None
    role: str | None = None


class HorizonAssessment(Model):
    horizon: Horizon
    horizon_label: str
    status: Literal['CURRENT', 'STALE', 'NO_ASSESSMENT']
    direction: str | None = None
    conviction: str | None = None
    scores: dict[str, float] | None = None
    volatility_level: str | None = None
    volatility_trend: str | None = None
    reliability: str | None = None
    assessed_at: str | None = None
    evidence: list[EvidenceItem] = []
    insufficient_reasons: list[str] = []
    outcome: dict | None = None


class RegimeOverview(Model):
    schema_version: str
    engine_version: str
    rule_version: str
    index: Index
    server_time: str
    market: dict
    feed: dict
    horizons: list[HorizonAssessment]
    history: dict
    engine: dict
    learning: dict
    notes: list[str]


class AssessmentRow(Model):
    id: str | None = None
    index: Index
    horizon: Horizon
    mode: Mode
    assessed_at: str
    session_date: str
    direction: str
    conviction: str | None = None
    scores: dict[str, float] | None = None
    volatility_level: str
    volatility_trend: str
    reliability: str
    rule_version: str
    outcome: dict | None = None


class AssessmentList(Model):
    index: Index
    mode: Mode
    total: int
    rows: list[AssessmentRow]


class Performance(Model):
    index: Index
    status: str
    historical: dict | None = None
    live: dict | None = None


def mount_regimes(app, service):
    @app.get('/api/v1/regimes/overview', response_model=RegimeOverview)
    def overview(index: Index = 'NIFTY'):
        return service.overview(index)

    @app.get('/api/v1/regimes/assessments', response_model=AssessmentList)
    def assessments(index: Index = 'NIFTY', horizon: Horizon | None = None, mode: Mode = 'LIVE', limit: int = Query(50, ge=1, le=500),
                    offset: int = Query(0, ge=0), run_id: str | None = Query(None, max_length=64)):
        return dict(index=index, mode=mode, **service.list_assessments(index, horizon, mode, limit, offset, run_id))

    @app.get('/api/v1/regimes/assessments/{assessment_id}')
    def assessment(assessment_id: str) -> dict:
        found = service.assessment(assessment_id[:36])
        if not found:
            raise HTTPException(404, 'Unknown assessment ID')
        return found

    @app.get('/api/v1/regimes/performance', response_model=Performance)
    def performance(index: Index = 'NIFTY'):
        return service.performance(index)

    @app.get('/api/v1/regimes/method')
    def method() -> dict:
        return service.method()

    @app.get('/api/v1/regimes/export')
    def export(index: Index = 'NIFTY', horizon: Horizon | None = None, mode: Mode = 'LIVE', limit: int = Query(5000, ge=1, le=20000)):
        data = service.list_assessments(index, horizon, mode, limit, 0)
        if not data['rows']:
            raise HTTPException(404, 'No assessments recorded for this selection')
        fields = ['id', 'index', 'horizon', 'mode', 'assessed_at', 'session_date', 'direction', 'conviction', 'bullish', 'sideways', 'bearish',
                  'volatility_level', 'volatility_trend', 'reliability', 'direction_coverage', 'target_start', 'target_end', 'reference_price', 'rule_version',
                  'inputs_digest', 'outcome_status', 'realized_return', 'realized_direction', 'direction_hit', 'realized_vol_annualized',
                  'realized_vol_level', 'vol_level_hit', 'realized_vol_trend', 'vol_trend_hit']
        out = io.StringIO()
        w = csv.DictWriter(out, fieldnames=fields, lineterminator='\n')
        w.writeheader()
        for r in data['rows']:
            s, t, o = r.get('scores') or {}, r.get('target') or {}, r.get('outcome') or {}
            w.writerow(dict(id=r['id'], index=r['index'], horizon=r['horizon'], mode=r['mode'], assessed_at=r['assessed_at'], session_date=r['session_date'],
                            direction=r['direction'], conviction=r['conviction'] or '', bullish=s.get('BULLISH', ''), sideways=s.get('SIDEWAYS', ''),
                            bearish=s.get('BEARISH', ''), volatility_level=r['volatility_level'], volatility_trend=r['volatility_trend'], reliability=r['reliability'],
                            direction_coverage=r.get('direction_coverage') if r.get('direction_coverage') is not None else '', target_start=t.get('start', ''),
                            target_end=t.get('end', ''), reference_price=(r.get('reference') or {}).get('price') or '', rule_version=r['rule_version'],
                            inputs_digest=r['inputs_digest'], outcome_status=o.get('status', 'PENDING'),
                            **{k: '' if o.get(k) is None else o.get(k) for k in ('realized_return', 'realized_direction', 'direction_hit', 'realized_vol_annualized',
                                                                                  'realized_vol_level', 'vol_level_hit', 'realized_vol_trend', 'vol_trend_hit')}))
        return Response(out.getvalue(), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="regime_assessments.csv"'})
