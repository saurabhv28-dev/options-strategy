"""Theta stall advisory API — live signals for the Review page sidebar."""
from datetime import date
from typing import Literal
from fastapi import HTTPException, Query
from backend.theta_stall import archived_theta_stall, theta_stall

Index = Literal['NIFTY', 'BANKNIFTY']


def mount_theta_stall(app, premium, market, recorder):
    @app.get('/api/v1/premiums/theta-stall')
    def get_theta_stall(index: Index = 'NIFTY', strike: float | None = Query(None, gt=0, le=1_000_000),
                        session: date | None = None, expiry: date | None = None) -> dict:
        if session is not None or expiry is not None:
            if session is None or expiry is None or expiry < session:
                raise HTTPException(422, 'Choose a session and an expiry on or after that session.')
            return archived_theta_stall(recorder, market, index, session, expiry, strike)
        return theta_stall(premium, market, index, strike=strike)
