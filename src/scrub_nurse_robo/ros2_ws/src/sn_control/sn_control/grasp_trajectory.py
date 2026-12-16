"""Retiming for a collision-checked, sampled Cartesian grasp path."""

from dataclasses import dataclass
from math import comb, isfinite, sqrt

import numpy as np


_MAX_WAYPOINTS = 2_000
_MAX_VALIDATION_STATES = 10_000
_MAX_LOCAL_REFINEMENTS = 6


def _joint_limit(value, name):
    limit = np.asarray(value, dtype=float)
    if limit.ndim == 0:
        limit = np.full(6, float(limit))
    if limit.shape != (6,) or not np.isfinite(limit).all() or np.any(limit <= 0):
        raise ValueError(name + ' must contain positive finite limits')
    return limit


def _waypoint_derivatives(positions, intervals):
    """Keep shared derivatives at the knots within each segment's convex hull."""
    secants = np.diff(positions, axis=0) / intervals[:, None]
    velocities = np.zeros_like(positions)
    accelerations = np.zeros_like(positions)
    previous, following = secants[:-1], secants[1:]
    left, right = intervals[:-1, None], intervals[1:, None]
    lower_speed = np.minimum(np.abs(previous), np.abs(following))
    same_direction = (lower_speed > 0) & (np.sign(previous) == np.sign(following))
    left_weight, right_weight = 2 * right + left, right + 2 * left
    left_relative = np.divide(lower_speed, np.abs(previous), out=np.zeros_like(previous), where=same_direction)
    right_relative = np.divide(lower_speed, np.abs(following), out=np.zeros_like(following), where=same_direction)
    # PCHIP's weighted harmonic slope. Limit both normalized endpoint speeds
    # to 1.25 so the acceleration intervals below both contain zero.
    denominator = left_weight * left_relative + right_weight * right_relative
    speed = np.divide((left_weight + right_weight) * lower_speed, denominator,
                      out=np.zeros_like(previous), where=same_direction)
    velocities[1:-1] = np.sign(previous) * np.minimum(speed, 1.25 * lower_speed)

    # Requiring 0 <= B1 <= B2 <= 1/2 <= B3 <= B4 <= 1 for normalized
    # Bezier controls yields an acceleration interval on either side of a knot.
    left_ratio = np.divide(velocities[1:-1], previous, out=np.zeros_like(previous), where=previous != 0)
    right_ratio = np.divide(velocities[1:-1], following, out=np.zeros_like(following), where=following != 0)
    left_a = (8 * left_ratio - 10) * previous / left
    left_b = 4 * left_ratio * previous / left
    right_a = -4 * right_ratio * following / right
    right_b = (10 - 8 * right_ratio) * following / right
    lower = np.maximum(np.minimum(left_a, left_b), np.minimum(right_a, right_b))
    upper = np.minimum(np.maximum(left_a, left_b), np.maximum(right_a, right_b))
    # A flat segment contributes [0, 0], so its endpoints cannot drift.
    estimate = 2 * (following - previous) / (left + right)
    accelerations[1:-1] = np.clip(estimate, lower, upper)
    return velocities, accelerations


def _control_points(positions, velocities, accelerations, intervals):
    h = intervals[:, None]
    q0, q1 = positions[:-1], positions[1:]
    return np.stack((
        q0,
        q0 + h * velocities[:-1] / 5,
        q0 + 2 * h * velocities[:-1] / 5 + h**2 * accelerations[:-1] / 20,
        q1 - 2 * h * velocities[1:] / 5 + h**2 * accelerations[1:] / 20,
        q1 - h * velocities[1:] / 5,
        q1,
    ), axis=1)


def _time_stretch(controls, intervals, velocity_limit, acceleration_limit):
    # The derivative of a Bezier curve lies in the hull of its derivative's
    # control points. These analytical bounds cover the entire segment.
    h = intervals[:, None, None]
    speed_ratio = np.max(np.abs(5 * np.diff(controls, axis=1) / h) / velocity_limit, axis=(1, 2))
    acceleration_ratio = np.max(
        np.abs(20 * np.diff(controls, n=2, axis=1) / h**2) / acceleration_limit, axis=(1, 2))
    return np.maximum(1., np.maximum(speed_ratio, np.sqrt(acceleration_ratio)))


def _initial_intervals(distance, path_acceleration, minimum):
    # Use a single rest-to-rest quintic along normalized joint distance to seed
    # timing. This gives end segments extra time without slowing every interior
    # segment just because the Cartesian path has many closely spaced samples.
    total = float(np.sum(distance))
    fraction = np.cumsum(distance)[:-1] / total
    lower, upper = np.zeros_like(fraction), np.ones_like(fraction)
    for _ in range(45):
        middle = (lower + upper) / 2.
        progress = middle**3 * (10. + middle * (-15. + 6. * middle))
        lower = np.where(progress < fraction, middle, lower)
        upper = np.where(progress < fraction, upper, middle)
    normalized_times = np.r_[0., (lower + upper) / 2., 1.]
    duration = max(1.875 * total, sqrt((10. / sqrt(3.)) * total / path_acceleration))
    return np.maximum(minimum, duration * np.diff(normalized_times))


def _spread_slowdowns(distance, intervals, path_acceleration):
    """Propagate each local speed cap forward and backward along the path."""
    # Speeds refer to segment midpoints in velocity-normalized joint distance.
    # v_next^2 <= v^2 + 2*a*ds. Reserve most acceleration for path curvature
    # and the quintic interpolator; the actual six axes are checked separately.
    centers = np.cumsum(distance) - .5 * distance
    ramp = 2. * (path_acceleration / 8.) * centers
    cap = (distance / intervals)**2
    forward = np.minimum.accumulate(cap - ramp) + ramp
    backward = np.minimum.accumulate((cap + ramp)[::-1])[::-1] - ramp
    speed2 = np.minimum(forward, backward)
    if np.any(speed2 <= 0.):
        # Loss of precision for an almost duplicate waypoint.
        return intervals
    # Round off peaks without raising a speed cap or shortening a segment.
    for _ in range(4):
        average = .25 * (speed2[:-2] + 2. * speed2[1:-1] + speed2[2:])
        speed2[1:-1] = np.minimum(speed2[1:-1], average)
    return np.maximum(intervals, distance / np.sqrt(speed2))


@dataclass(frozen=True)
class GraspTrajectory:
    """Waypoint positions, velocities and accelerations for ros2_control splines."""

    times: np.ndarray
    positions: np.ndarray
    velocities: np.ndarray
    accelerations: np.ndarray
    _controls: np.ndarray

    @property
    def duration(self):
        return float(self.times[-1])

    def validation_positions(self, max_joint_step=.025):
        """Sample the actual quintics, with at least a midpoint on each segment."""
        if not isfinite(max_joint_step) or max_joint_step <= 0:
            raise ValueError('max_joint_step must be positive and finite')
        # The derivative wrt normalized segment time is a degree-four Bezier.
        # Its control points bound its maximum, so this also bounds gaps between checks.
        travel_bounds = 5 * np.max(np.abs(np.diff(self._controls, axis=1)), axis=(1, 2))
        with np.errstate(over='ignore'):
            counts = np.maximum(2, 2 * np.ceil((travel_bounds / 2) / max_joint_step))
        if counts.sum() + 1 > _MAX_VALIDATION_STATES:
            raise ValueError('Grasp trajectory has too many collision validation states')
        samples = [self.positions[:1]]
        weights_by_count = {}
        for controls, count in zip(self._controls, counts.astype(int)):
            if count not in weights_by_count:
                u = np.linspace(0., 1., count + 1)[1:]
                weights_by_count[count] = np.column_stack([
                    comb(5, k) * u**k * (1. - u)**(5 - k) for k in range(6)])
            samples.append(weights_by_count[count] @ controls)
        return np.concatenate(samples)


def plan_grasp_trajectory(positions, velocity_limit, acceleration_limit, *,
                          min_segment_duration=.02, local_retiming=True):
    """Build C2 quintic segments through joint samples, with independently bounded axes.

    The first and last knots represent standstill. Interior knots share velocity
    and acceleration across their adjacent segments so the controller can pass
    through the approach waypoint without a stop. Position monotonicity on each
    axis keeps the spline within the corresponding two checked joint samples.
    Disable local retiming to retain the original uniform timing for held tools.
    """
    q = np.asarray(positions, dtype=float)
    if (q.ndim != 2 or q.shape[1] != 6 or not 2 <= len(q) <= _MAX_WAYPOINTS
            or not np.isfinite(q).all()):
        raise ValueError(f'Grasp path must contain 2 to {_MAX_WAYPOINTS} finite six-axis waypoints')
    velocity_limit = _joint_limit(velocity_limit, 'velocity_limit')
    acceleration_limit = _joint_limit(acceleration_limit, 'acceleration_limit')
    if not isfinite(min_segment_duration) or min_segment_duration <= 0:
        raise ValueError('min_segment_duration must be positive and finite')
    q = q[np.r_[True, np.any(q[1:] != q[:-1], axis=1)]]  # No hold at duplicated Cartesian samples.
    if len(q) < 2:
        raise ValueError('Grasp path has no joint motion')

    try:
        with np.errstate(over='raise', divide='raise', invalid='raise'):
            distance = np.max(np.abs(np.diff(q, axis=0)) / velocity_limit, axis=1)
            path_acceleration = np.min(acceleration_limit / velocity_limit)
            intervals = _initial_intervals(distance, path_acceleration, min_segment_duration)
            refinements = _MAX_LOCAL_REFINEMENTS if local_retiming else 0
            best = None
            # Pass zero is the original feasible plan. Each change in timing
            # affects both neighbors, so rebuild and bound the entire spline.
            for attempt in range(refinements + 1):
                velocities, accelerations = _waypoint_derivatives(q, intervals)
                controls = _control_points(q, velocities, accelerations, intervals)
                stretch = _time_stretch(controls, intervals, velocity_limit, acceleration_limit)
                # Uniform residual correction preserves the normalized controls
                # used for collision sampling. Leave margin for ROS nanoseconds.
                residual = np.max(stretch)
                scale = residual * 1.000001
                times = np.r_[0., np.cumsum(intervals * scale)]
                if best is None or times[-1] < best.duration:
                    best = GraspTrajectory(times, q, velocities / scale, accelerations / scale**2, controls)
                if attempt == refinements or residual <= 1.:
                    break
                intervals = _spread_slowdowns(distance, intervals * stretch, path_acceleration)
                if np.sum(intervals) >= best.duration:
                    break  # Local refinements only increase individual intervals.
    except FloatingPointError as error:
        raise ValueError('Grasp trajectory retiming is not finite') from error
    return best
