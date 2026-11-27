"""M9 performance review API: daily hindsight reports, repeating findings and the user's decisions on them."""
from datetime import date
from typing import Literal
from fastapi import HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel
from backend.market_calendar import IST
from backend.review_service import ReviewError


class DecisionBody(BaseModel):
    key: str
    status: Literal['IMPLEMENTED', 'DISMISSED', 'CLEAR']
    note: str | None = None
    session_date: str | None = None


def mount_review(app, review):
    def guard(request):
        g = getattr(app.state, 'guard', None)
        if g:
            g(request)

    def need_db():
        if review.db is None:
            raise HTTPException(503, 'Review storage unavailable')

    def fail(exc):
        raise HTTPException(exc.status, exc.code)

    @app.get('/api/v1/review/status')
    def review_status() -> dict:
        return review.status()

    @app.get('/api/v1/review/reports')
    def review_reports(limit: int = Query(60, ge=1, le=500)) -> dict:
        need_db()
        return dict(reports=review.list_reports(limit))

    @app.get('/api/v1/review/reports/{session}')
    def review_report(session: date) -> dict:
        need_db()
        try:
            return review.report(str(session))
        except ReviewError as exc:
            fail(exc)

    @app.get('/api/v1/review/reports/{session}/markdown')
    def review_markdown(session: date):
        need_db()
        try:
            text = review.markdown(str(session))
        except ReviewError as exc:
            fail(exc)
        return Response(text, media_type='text/markdown', headers={'Content-Disposition': 'attachment; filename="review_%s.md"' % session})

    @app.post('/api/v1/review/run')
    def review_run(request: Request, session: date | None = None) -> dict:
        guard(request)
        need_db()
        day = session
        if day is None:
            today = str(review.market.clock().astimezone(IST).date())
            days = review.sessions(today, 1)
            if not days:
                raise HTTPException(422, 'NOT_A_SESSION')
            day = date.fromisoformat(days[-1])
        try:
            return review.review(day, 'MANUAL')
        except ReviewError as exc:
            fail(exc)

    @app.get('/api/v1/review/recurring')
    def review_recurring() -> dict:
        need_db()
        return review.recurring()

    @app.post('/api/v1/review/decisions')
    def review_decide(request: Request, body: DecisionBody) -> dict:
        guard(request)
        need_db()
        return dict(key=body.key, decision=review.decide(body.key, body.status, body.note, body.session_date))
