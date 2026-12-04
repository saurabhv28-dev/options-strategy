"""FastAPI routes for the PBS replay system."""
from typing import Literal
from fastapi import HTTPException
from pydantic import BaseModel, Field
from backend.replay_service import ReplayManager

Speed = Literal["1x", "10x", "60x", "max"]


class StartBody(BaseModel):
    feed_id: str
    speed: Speed = "1x"


class SpeedBody(BaseModel):
    speed: Speed


def mount_replay(app, replay: ReplayManager):

    @app.get("/api/v1/replay/feeds")
    def list_feeds():
        return {"feeds": replay.list_feeds()}

    @app.post("/api/v1/replay/start")
    def start_replay(body: StartBody):
        result = replay.start(body.feed_id, body.speed)
        if "error" in result:
            raise HTTPException(status_code=404, detail=result)
        return result

    @app.get("/api/v1/replay/state")
    def replay_state():
        return replay.state()

    @app.post("/api/v1/replay/speed")
    def set_speed(body: SpeedBody):
        return replay.set_speed(body.speed)

    @app.post("/api/v1/replay/stop")
    def stop_replay():
        return replay.stop()

    @app.get("/api/v1/replay/active")
    def replay_active():
        return replay.replay_status()

    @app.get("/api/v1/replay/runs")
    def replay_runs():
        """Return the active replay as a Run list, compatible with the Positions page."""
        run = replay.as_run()
        if not run:
            return {"status": "OK", "runs": [], "book": "REPLAY"}
        return {"status": "OK", "runs": [run], "book": "REPLAY"}

    @app.get("/api/v1/replay/runs/{run_id}")
    def replay_run_detail(run_id: str):
        """Return replay RunDetail, compatible with the Positions page RunView."""
        if run_id != "replay-live":
            raise HTTPException(status_code=404, detail="Not a replay run")
        detail = replay.as_run_detail()
        if not detail:
            raise HTTPException(status_code=404, detail="No active replay")
        return detail
