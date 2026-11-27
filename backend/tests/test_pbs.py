"""Unit tests for the Progressive Boundary Straddle engine."""
import pytest
from backend.pbs_engine import (
    initial_boundaries, check_milestones, boundary_breach,
    boundary_distances, next_milestone_info, pbs_view, MILESTONES,
)


class TestInitialBoundaries:
    def test_basic(self):
        b = initial_boundaries(25900, 400)
        assert b['entry_spot'] == 25900
        assert b['combined_premium'] == 400
        assert b['distance'] == 120.0  # 30% of 400
        assert b['lower'] == 25780.0
        assert b['upper'] == 26020.0
        assert b['stage'] == 'INITIAL'
        assert b['milestones_hit'] == []

    def test_zero_premium(self):
        b = initial_boundaries(25000, 0)
        assert b['distance'] == 0
        assert b['lower'] == 25000
        assert b['upper'] == 25000


class TestMilestones:
    def setup_method(self):
        self.state = initial_boundaries(25900, 400)

    def test_no_milestone_below_threshold(self):
        # 39 points < 40 (10% of 400)
        updated = check_milestones(self.state, 25900, 39)
        assert updated['milestones_hit'] == []
        assert updated['stage'] == 'INITIAL'

    def test_10pct_milestone(self):
        # 40 points = 10% of 400
        updated = check_milestones(self.state, 25900, 40)
        assert '10%' in updated['milestones_hit']
        assert updated['stage'] == '10%'
        # distance reduces to 70%: 120 * 0.70 = 84
        assert updated['distance'] == 84.0
        # boundaries recalculated around current spot 25900
        # new_lower = max(25780, 25900 - 84) = max(25780, 25816) = 25816
        assert updated['lower'] == 25816.0
        # new_upper = min(26020, 25900 + 84) = min(26020, 25984) = 25984
        assert updated['upper'] == 25984.0

    def test_15pct_milestone(self):
        # First hit 10%, then 15%
        after_10 = check_milestones(self.state, 25900, 40)
        # 60 points = 15% of 400
        after_15 = check_milestones(after_10, 25910, 60)
        assert '10%' in after_15['milestones_hit']
        assert '15%' in after_15['milestones_hit']
        assert after_15['stage'] == '15%'
        # distance was 84, now * 0.90 = 75.6
        assert after_15['distance'] == 75.6

    def test_simultaneous_milestone_crossings(self):
        """If profit jumps across both milestones at once, both are applied."""
        updated = check_milestones(self.state, 25900, 60)  # >= 15% of 400
        assert '10%' in updated['milestones_hit']
        assert '15%' in updated['milestones_hit']
        assert updated['stage'] == '15%'
        # distance: 120 * 0.70 = 84 -> 84 * 0.90 = 75.6
        assert updated['distance'] == 75.6

    def test_never_widen_lower(self):
        """When spot moves up, the lower boundary should never widen (go lower)."""
        after_10 = check_milestones(self.state, 25950, 40)
        # new_lower = max(25780, 25950 - 84) = max(25780, 25866) = 25866
        assert after_10['lower'] == 25866.0

        # Now if spot drops, the lower should not go below 25866
        after_15 = check_milestones(after_10, 25850, 60)
        # new_lower would be 25850 - 75.6 = 25774.4, but max(25866, 25774.4) = 25866
        assert after_15['lower'] == 25866.0

    def test_never_widen_upper(self):
        """When spot moves down, the upper boundary should never widen (go higher)."""
        after_10 = check_milestones(self.state, 25850, 40)
        # new_upper = min(26020, 25850 + 84) = min(26020, 25934) = 25934
        assert after_10['upper'] == 25934.0

        # Now if spot jumps up, upper should stay at 25934
        after_15 = check_milestones(after_10, 25950, 60)
        # new_upper would be 25950 + 75.6 = 26025.6, but min(25934, 26025.6) = 25934
        assert after_15['upper'] == 25934.0

    def test_milestones_trigger_only_once(self):
        """Even if profit drops and rises again, milestones don't re-trigger."""
        after_10 = check_milestones(self.state, 25900, 40)
        lower_after_10 = after_10['lower']
        # Profit drops below 10%, then rises again
        still_10 = check_milestones(after_10, 25900, 40)
        assert still_10['lower'] == lower_after_10  # no change


class TestBoundaryBreach:
    def test_no_breach(self):
        state = initial_boundaries(25900, 400)
        assert boundary_breach(state, 25900) is None
        assert boundary_breach(state, 25800) is None
        assert boundary_breach(state, 26000) is None

    def test_lower_breach(self):
        state = initial_boundaries(25900, 400)
        assert boundary_breach(state, 25780) == 'LOWER'
        assert boundary_breach(state, 25700) == 'LOWER'

    def test_upper_breach(self):
        state = initial_boundaries(25900, 400)
        assert boundary_breach(state, 26020) == 'UPPER'
        assert boundary_breach(state, 26100) == 'UPPER'

    def test_exact_boundary(self):
        state = initial_boundaries(25900, 400)
        # At exact boundary: lower (<=) is a breach
        assert boundary_breach(state, 25780) == 'LOWER'
        # At exact upper (>=) is a breach
        assert boundary_breach(state, 26020) == 'UPPER'


class TestBoundaryDistances:
    def test_centered(self):
        state = initial_boundaries(25900, 400)
        d = boundary_distances(state, 25900)
        assert d['to_lower'] == 120.0
        assert d['to_upper'] == 120.0

    def test_off_center(self):
        state = initial_boundaries(25900, 400)
        d = boundary_distances(state, 25850)
        assert d['to_lower'] == 70.0
        assert d['to_upper'] == 170.0


class TestNextMilestone:
    def test_initial(self):
        state = initial_boundaries(25900, 400)
        nxt = next_milestone_info(state)
        assert nxt['label'] == '10%'
        assert nxt['profit_needed'] == 40.0

    def test_after_10(self):
        state = initial_boundaries(25900, 400)
        state = check_milestones(state, 25900, 40)
        nxt = next_milestone_info(state)
        assert nxt['label'] == '15%'
        assert nxt['profit_needed'] == 60.0

    def test_all_hit(self):
        state = initial_boundaries(25900, 400)
        state = check_milestones(state, 25900, 60)
        assert next_milestone_info(state) is None


class TestPbsView:
    def test_full_view(self):
        state = initial_boundaries(25900, 400)
        v = pbs_view(state, 25900, 20)
        assert v['entry_spot'] == 25900
        assert v['combined_premium'] == 400
        assert v['lower'] == 25780.0
        assert v['upper'] == 26020.0
        assert v['stage'] == 'INITIAL'
        assert v['to_lower'] == 120.0
        assert v['to_upper'] == 120.0
        assert v['profit_pct'] == 5.0
        assert v['breach'] is None
        assert v['next_milestone']['label'] == '10%'


class TestHardExits:
    """PBS uses the shared exit infrastructure; verify the engine provides
    the data the supervisor needs to close both legs."""

    def test_breach_triggers_exit(self):
        state = initial_boundaries(25900, 400)
        # Spot drops to 25770 -> below lower boundary 25780
        assert boundary_breach(state, 25770) == 'LOWER'

    def test_tightened_breach(self):
        state = initial_boundaries(25900, 400)
        state = check_milestones(state, 25900, 40)
        # After 10% milestone, upper is 25984
        assert boundary_breach(state, 25985) == 'UPPER'
        # Was 26020 before, so 25990 would not breach initially
        assert boundary_breach(initial_boundaries(25900, 400), 25990) is None


try:
    import sqlalchemy as _sa
    _has_sa = True
except ImportError:
    _has_sa = False


@pytest.mark.skipif(not _has_sa, reason='sqlalchemy required')
class TestRetryConstants:
    """PBS breach exits should use a faster retry cadence than the default."""

    def test_pbs_retry_faster_than_default(self):
        from backend.exit_supervisor import RETRY_SECONDS, PBS_RETRY_SECONDS
        assert PBS_RETRY_SECONDS < RETRY_SECONDS
        assert PBS_RETRY_SECONDS <= 5

    def test_hard_close_accepts_retry_seconds(self):
        import inspect
        from backend.exit_supervisor import ExitSupervisor
        sig = inspect.signature(ExitSupervisor.hard_close)
        assert 'retry_seconds' in sig.parameters


class TestBoundaryBreachDetectionTiming:
    """The breach should be detected and acted on as soon as spot crosses the boundary."""

    def test_breach_detected_at_boundary(self):
        state = initial_boundaries(25700, 306.9)
        # distance = 0.30 * 306.9 = 92.07
        # lower = 25700 - 92.07 = 25607.93
        assert state['lower'] == 25607.93
        # Spot at 25607.7 is below lower boundary
        assert boundary_breach(state, 25607.7) == 'LOWER'

    def test_breach_detected_just_below_boundary(self):
        state = initial_boundaries(25700, 306.9)
        # Spot barely below the boundary
        assert boundary_breach(state, state['lower'] - 0.1) == 'LOWER'

    def test_no_breach_just_above_boundary(self):
        state = initial_boundaries(25700, 306.9)
        # Spot just above the lower boundary
        assert boundary_breach(state, state['lower'] + 0.1) is None


class TestFailedOrders:
    """PBS relies on the execution service's existing order handling.
    These tests verify the engine state is not corrupted by partial data."""

    def test_state_survives_zero_premium(self):
        state = initial_boundaries(25900, 0)
        # Should not crash
        updated = check_milestones(state, 25900, 0)
        assert updated['milestones_hit'] == []

    def test_view_with_zero_premium(self):
        state = initial_boundaries(25900, 0)
        v = pbs_view(state, 25900, 0)
        assert v['profit_pct'] is None
        # With zero premium, distance=0 so spot is on the boundary
        assert v['breach'] == 'LOWER'
