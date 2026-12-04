"""PBS replay service: drives synthetic feeds through the REAL pbs_engine code path.

Uses pbs_initial, check_milestones, boundary_breach, pbs_view — the same functions
the live exit_supervisor and execution_service call — so behaviour is guaranteed identical.

The replay runs in a background thread with a simulated clock. Speed can be changed on the fly.
"""
import json
import threading
import time
from datetime import datetime, time as dtime
from pathlib import Path
from typing import Literal

from backend.pbs_engine import (
    initial_boundaries as pbs_initial,
    check_milestones as pbs_milestones,
    boundary_breach as pbs_breach,
    pbs_view,
)
from backend.synth.pbs_replay import load_feed, SLIPPAGE_PER_SIDE

FEEDS_DIR = Path(__file__).parent / "synth" / "feeds"
BREACH_CHECK_INTERVAL = 2       # seconds between boundary checks (matches live ~2s)
SQUAREOFF_TIME = dtime(15, 15)
LOT_SIZE = 25
BANK_NIFTY_LOT = 25

Speed = Literal["1x", "10x", "60x", "max"]
SPEED_FACTOR = {"1x": 1, "10x": 10, "60x": 60, "max": 0}


class ReplaySession:
    """One active replay. Holds all state: PBS boundaries, leg info, P&L path."""

    def __init__(self, feed_id: str, rows: list[dict], speed: Speed = "1x"):
        self.feed_id = feed_id
        self.rows = rows
        self.speed: Speed = speed
        self.lock = threading.Lock()

        # entry at first row
        entry = rows[0]
        self.entry_spot = entry["spot"]
        self.entry_call = entry["call_ltp"]
        self.entry_put = entry["put_ltp"]
        self.combined_premium = self.entry_call + self.entry_put
        self.call_strike = entry["call_strike"]
        self.put_strike = entry["put_strike"]
        self.lot_size = entry.get("call_qty") or BANK_NIFTY_LOT

        # slippage on entry
        self.entry_call_fill = self.entry_call - SLIPPAGE_PER_SIDE
        self.entry_put_fill = self.entry_put - SLIPPAGE_PER_SIDE
        self.entry_credit = self.entry_call_fill + self.entry_put_fill

        # PBS state — REAL pbs_engine
        self.pbs = pbs_initial(self.entry_spot, self.combined_premium)

        # tick cursor
        self.tick = 0
        self.status: Literal["RUNNING", "FINISHED", "STOPPED"] = "RUNNING"
        self.exit_reason: str | None = None

        # current row cache
        self._cur = entry
        self._pnl_points = 0.0
        self._peak_pnl = 0.0
        self._worst_pnl = 0.0

        # milestones log
        self.milestones_log: list[dict] = []

        # path samples for the chart (every 30s)
        self.path: list[dict] = []

        # background thread
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        with self.lock:
            if self.status == "RUNNING":
                self.status = "STOPPED"
                self.exit_reason = "USER_STOPPED"

    def set_speed(self, speed: Speed):
        with self.lock:
            self.speed = speed

    def _delta_2m(self):
        """Seller-view rupee change of each leg over the last 2 minutes of replay time (falling premium is positive)."""
        cur = self._cur
        ts = cur["timestamp"]
        if not isinstance(ts, datetime):
            return None, None
        j = min(self.tick, len(self.rows) - 1)
        while j > 0 and (ts - self.rows[j]["timestamp"]).total_seconds() < 120:
            j -= 1
        old = self.rows[j]
        if (ts - old["timestamp"]).total_seconds() < 120:
            return None, None
        return (round((old["call_ltp"] - cur["call_ltp"]) * self.lot_size, 2),
                round((old["put_ltp"] - cur["put_ltp"]) * self.lot_size, 2))

    def state_snapshot(self) -> dict:
        """Current state in shapes the frontend PbsPanel and leg table expect."""
        with self.lock:
            row = self._cur
            spot = row["spot"]
            call_ltp = row["call_ltp"]
            put_ltp = row["put_ltp"]
            current_premium = call_ltp + put_ltp
            pnl_pts = self._pnl_points

            # pbs_view — REAL pbs_engine function
            pbs = pbs_view(self.pbs, spot, pnl_pts)
            ce_d2, pe_d2 = self._delta_2m()

            # Legs in the same shape as RunDetail.legs
            legs = [
                {
                    "id": "replay-ce",
                    "option_type": "CE",
                    "side": "SELL",
                    "strike": self.call_strike,
                    "quantity": self.lot_size,
                    "entry_price": round(self.entry_call_fill, 2),
                    "ltp": round(call_ltp, 2),
                    "status": "CLOSED" if self.status == "FINISHED" else "OPEN",
                    "pnl_points": round(self.entry_call_fill - call_ltp, 2),
                    "pnl_rupees": round((self.entry_call_fill - call_ltp) * self.lot_size, 2),
                    "tradingsymbol": f"BANKNIFTY{int(self.call_strike)}CE",
                    "opened_by": "ENTRY",
                    "entry_at": self.rows[0]["timestamp"].isoformat() if isinstance(self.rows[0]["timestamp"], datetime) else self.rows[0]["timestamp"],
                    "entry_basis": "REPLAY",
                    "quote_status": "REPLAY",
                    "premium_delta": ce_d2,
                    "exit_price": round(call_ltp + SLIPPAGE_PER_SIDE, 2) if self.status == "FINISHED" else None,
                },
                {
                    "id": "replay-pe",
                    "option_type": "PE",
                    "side": "SELL",
                    "strike": self.put_strike,
                    "quantity": self.lot_size,
                    "entry_price": round(self.entry_put_fill, 2),
                    "ltp": round(put_ltp, 2),
                    "status": "CLOSED" if self.status == "FINISHED" else "OPEN",
                    "pnl_points": round(self.entry_put_fill - put_ltp, 2),
                    "pnl_rupees": round((self.entry_put_fill - put_ltp) * self.lot_size, 2),
                    "tradingsymbol": f"BANKNIFTY{int(self.put_strike)}PE",
                    "opened_by": "ENTRY",
                    "entry_at": self.rows[0]["timestamp"].isoformat() if isinstance(self.rows[0]["timestamp"], datetime) else self.rows[0]["timestamp"],
                    "entry_basis": "REPLAY",
                    "quote_status": "REPLAY",
                    "premium_delta": pe_d2,
                    "exit_price": round(put_ltp + SLIPPAGE_PER_SIDE, 2) if self.status == "FINISHED" else None,
                },
            ]

            gross_pnl_rupees = round(pnl_pts * self.lot_size, 2)
            slippage_rupees = round(SLIPPAGE_PER_SIDE * 4 * self.lot_size, 2) if self.status == "FINISHED" else round(SLIPPAGE_PER_SIDE * 2 * self.lot_size, 2)

            # Exit row
            exit_cost = None
            if self.status == "FINISHED":
                exit_cost = round((call_ltp + SLIPPAGE_PER_SIDE) + (put_ltp + SLIPPAGE_PER_SIDE), 2)
                net_pnl_pts = round(self.entry_credit - exit_cost, 2)
            else:
                net_pnl_pts = round(pnl_pts, 2)

            return {
                "status": self.status,
                "exit_reason": self.exit_reason,
                "feed_id": self.feed_id,
                "speed": self.speed,
                "tick": self.tick,
                "total_ticks": len(self.rows),
                "progress_pct": round(100 * self.tick / max(len(self.rows), 1), 1),
                "timestamp": row["timestamp"].strftime("%H:%M:%S") if isinstance(row["timestamp"], datetime) else str(row["timestamp"]),
                "spot": round(spot, 2),
                "pbs": pbs,
                "legs": legs,
                "totals": {
                    "pnl_rupees": gross_pnl_rupees,
                    "net_pnl_rupees": round(net_pnl_pts * self.lot_size, 2) if self.status == "FINISHED" else gross_pnl_rupees,
                    "pnl_points": round(pnl_pts, 2),
                    "peak_pnl_points": round(self._peak_pnl, 2),
                    "worst_pnl_points": round(self._worst_pnl, 2),
                    "entry_credit": round(self.entry_credit, 2),
                    "combined_premium": round(self.combined_premium, 2),
                    "slippage_total": round(SLIPPAGE_PER_SIDE * 4, 2),
                    "complete": True,
                    "premium_change_rupees": round(ce_d2 + pe_d2, 2) if ce_d2 is not None and pe_d2 is not None else None,
                },
                "entry": {
                    "spot": self.entry_spot,
                    "call_fill": round(self.entry_call_fill, 2),
                    "put_fill": round(self.entry_put_fill, 2),
                    "credit": round(self.entry_credit, 2),
                    "call_strike": self.call_strike,
                    "put_strike": self.put_strike,
                },
                "milestones": self.milestones_log,
                "path": list(self.path),
                "lot_size": self.lot_size,
            }

    # ---- background replay loop ----

    def _run_loop(self):
        last_check_sec = -BREACH_CHECK_INTERVAL
        i = 0
        while i < len(self.rows) and not self._stop.is_set():
            row = self.rows[i]

            with self.lock:
                self._cur = row
                self.tick = i
                spot = row["spot"]
                call_ltp = row["call_ltp"]
                put_ltp = row["put_ltp"]
                current_premium = call_ltp + put_ltp
                pnl_pts = self.entry_credit - current_premium
                self._pnl_points = pnl_pts

                if pnl_pts > self._peak_pnl:
                    self._peak_pnl = pnl_pts
                if pnl_pts < self._worst_pnl:
                    self._worst_pnl = pnl_pts

                # sample path every 30s
                if i % 30 == 0:
                    ts_str = row["timestamp"].strftime("%H:%M:%S") if isinstance(row["timestamp"], datetime) else str(row["timestamp"])
                    self.path.append({
                        "second": i,
                        "time": ts_str,
                        "spot": round(spot, 2),
                        "call_ltp": round(call_ltp, 2),
                        "put_ltp": round(put_ltp, 2),
                        "combined_premium": round(current_premium, 2),
                        "pnl_points": round(pnl_pts, 2),
                        "lower": self.pbs["lower"],
                        "upper": self.pbs["upper"],
                        "stage": self.pbs["stage"],
                    })

                # boundary check every BREACH_CHECK_INTERVAL — same as exit_supervisor.fast()
                if i - last_check_sec >= BREACH_CHECK_INTERVAL:
                    last_check_sec = i

                    # milestones — REAL pbs_engine
                    old_stage = self.pbs["stage"]
                    self.pbs = pbs_milestones(self.pbs, spot, pnl_pts)
                    if self.pbs["stage"] != old_stage:
                        ts_str = row["timestamp"].strftime("%H:%M:%S") if isinstance(row["timestamp"], datetime) else str(row["timestamp"])
                        self.milestones_log.append({
                            "second": i,
                            "time": ts_str,
                            "stage": self.pbs["stage"],
                            "new_lower": self.pbs["lower"],
                            "new_upper": self.pbs["upper"],
                            "pnl": round(pnl_pts, 2),
                        })

                    # breach — REAL pbs_engine
                    breach = pbs_breach(self.pbs, spot)
                    if breach:
                        self.status = "FINISHED"
                        self.exit_reason = f"BOUNDARY_{breach}"
                        return

                # 15:15 square-off
                ts = row["timestamp"]
                if isinstance(ts, datetime) and ts.time() >= SQUAREOFF_TIME:
                    self.status = "FINISHED"
                    self.exit_reason = "SQUAREOFF_1515"
                    return

                speed = self.speed

            # sleep between ticks based on speed
            if speed != "max":
                factor = SPEED_FACTOR[speed]
                time.sleep(1.0 / factor if factor > 0 else 0)

            i += 1

        with self.lock:
            if self.status == "RUNNING":
                self.status = "FINISHED"
                self.exit_reason = "END_OF_FEED"


class ReplayManager:
    """Manages at most one active replay session."""

    def __init__(self):
        self.session: ReplaySession | None = None
        self.lock = threading.Lock()

    def list_feeds(self) -> list[dict]:
        manifest_path = FEEDS_DIR / "manifest.json"
        if not manifest_path.exists():
            return []
        with open(manifest_path) as f:
            manifest = json.load(f)
        return [{
            "id": e["filename"].replace(".csv", ""),
            "filename": e["filename"],
            "dte": e.get("dte_bucket", ""),
            "regime": e.get("regime", ""),
            "label": f"{e.get('dte_bucket', '')} × {e.get('regime', '')}",
            "source": e.get("source", ""),
            "n_real_days": e.get("n_real_days", 0),
        } for e in manifest]

    def start(self, feed_id: str, speed: Speed = "1x") -> dict:
        with self.lock:
            if self.session and self.session.status == "RUNNING":
                self.session.stop()

            # find the feed file
            csv_path = FEEDS_DIR / (feed_id + ".csv")
            if not csv_path.exists():
                # try with .csv already in the id
                csv_path = FEEDS_DIR / feed_id
                if not csv_path.exists():
                    return {"error": "FEED_NOT_FOUND", "feed_id": feed_id}

            rows = load_feed(csv_path)
            if not rows:
                return {"error": "EMPTY_FEED"}

            self.session = ReplaySession(feed_id, rows, speed)
            return self.session.state_snapshot()

    def state(self) -> dict:
        with self.lock:
            if not self.session:
                return {"status": "NO_SESSION"}
            return self.session.state_snapshot()

    def set_speed(self, speed: Speed) -> dict:
        with self.lock:
            if not self.session:
                return {"status": "NO_SESSION"}
            self.session.set_speed(speed)
            return {"speed": speed}

    def stop(self) -> dict:
        with self.lock:
            if not self.session:
                return {"status": "NO_SESSION"}
            self.session.stop()
            return self.session.state_snapshot()

    def is_active(self) -> bool:
        with self.lock:
            return self.session is not None and self.session.status == "RUNNING"

    def replay_status(self) -> dict:
        with self.lock:
            if not self.session:
                return {"active": False}
            return {
                "active": self.session.status == "RUNNING",
                "feed_id": self.session.feed_id,
                "status": self.session.status,
                "spot": round(self.session._cur["spot"], 2) if self.session._cur else None,
            }

    def as_run(self) -> dict | None:
        """Return replay position in the same shape as the Run type the positions page expects."""
        with self.lock:
            if not self.session:
                return None
            s = self.session
            snap = s.state_snapshot()
            is_open = s.status == "RUNNING"
            pnl_pts = snap["totals"]["pnl_points"]
            pnl_rs = snap["totals"]["pnl_rupees"]
            return {
                "id": "replay-live",
                "strategy": "PROGRESSIVE_BOUNDARY_STRADDLE",
                "index_symbol": "BANKNIFTY",
                "expiry": "REPLAY",
                "mode": "REPLAY",
                "status": "OPEN" if is_open else "CLOSED",
                "config": {"pbs_state": s.pbs, "feed_id": s.feed_id},
                "opened_at": s.rows[0]["timestamp"].isoformat() if isinstance(s.rows[0]["timestamp"], datetime) else str(s.rows[0]["timestamp"]),
                "closed_at": None if is_open else (s._cur["timestamp"].isoformat() if isinstance(s._cur["timestamp"], datetime) else str(s._cur["timestamp"])),
                "realized_pnl": round(pnl_pts * s.lot_size, 2) if not is_open else None,
                "charges_rupees": 0,
                "net_pnl": round(pnl_pts * s.lot_size, 2) if not is_open else None,
                "legs": snap["legs"],
                "spot": snap["spot"],
                "totals": {
                    "pnl_rupees": pnl_rs,
                    "partial_pnl_rupees": pnl_rs,
                    "complete": not is_open,
                    "entry_credit_rupees": round(snap["entry"]["credit"] * s.lot_size, 2),
                    "pnl_pct_of_credit": round(100 * pnl_pts / snap["entry"]["credit"], 1) if snap["entry"]["credit"] else None,
                    "open_legs": 2 if is_open else 0,
                    "closed_legs": 0 if is_open else 2,
                    "adjustments": 0,
                    "charges_paid_rupees": 0,
                    "est_exit_charges_rupees": 0,
                    "net_pnl_rupees": pnl_rs,
                    "partial_net_pnl_rupees": pnl_rs,
                    "momentum_pct": None,
                    "nifty_change_pts": None,
                    "premium_change_pts": None,
                    "momentum_samples": None,
                },
            }

    def as_run_detail(self) -> dict | None:
        """Return replay position in RunDetail shape (Run + extras)."""
        run = self.as_run()
        if not run:
            return None
        with self.lock:
            if not self.session:
                return None
            snap = self.session.state_snapshot()
        run["broker_activity"] = []
        run["analysis"] = {"status": "NOT_AVAILABLE", "patterns": []}
        run["suggestions"] = []
        run["events"] = [
            {"id": "replay-entry", "at": run["opened_at"], "kind": "ENTRY", "status": "FILLED", "message": f"Replay entry from feed {snap['feed_id']}"},
        ]
        if snap.get("exit_reason"):
            run["events"].append({"id": "replay-exit", "at": run.get("closed_at") or run["opened_at"], "kind": "EXIT", "status": "FILLED", "message": snap["exit_reason"]})
        run["adjustable"] = False
        run["auto_supported"] = False
        run["adjust_modes"] = []
        run["exit"] = None
        run["pbs"] = snap.get("pbs")
        run["diagonal"] = None
        return run
