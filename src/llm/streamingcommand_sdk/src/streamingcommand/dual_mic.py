"""Causal RMS sidechain. Both PCM tracks stay byte-for-byte intact."""
from array import array
from bisect import bisect_right
from collections import Counter, deque
from dataclasses import asdict, dataclass
import math
import sys


def make_gate(asr, spec, base_vad, guard):
    """Build a per-session v3 gate around the same primary VAD as a mono session."""
    from ._runtime.streaming import AcousticGateVAD, DEFAULT_GATE_CONFIG, configured_vad, make_vad

    def native():
        detector = configured_vad(asr, spec)
        if detector is None:
            detector = AcousticGateVAD(make_vad(2), getattr(asr, "vad_gate_config", DEFAULT_GATE_CONFIG))
        return detector

    factory = native if base_vad is None and spec.vad_source == "webrtc" else None
    return DualMicGateVAD(native() if base_vad is None else base_vad,
                          GateSettings.v3(stop_guard_enabled=guard), new_webrtc_vad=factory)


def samples_of(pcm):
    samples = array("h", pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def rms_dbfs(pcm):
    if not pcm:
        return -120.0
    samples = samples_of(pcm)
    power = sum(x * x for x in samples) / (len(samples) * 32768 ** 2)
    return round(10 * math.log10(max(power, 1e-12)), 4)


def percentiles(values):
    ordered = sorted(values)
    if not ordered:
        return dict.fromkeys(("p10", "p50", "p90"))
    result = {}
    for key, q in (("p10", .1), ("p50", .5), ("p90", .9)):
        position = (len(ordered) - 1) * q
        i = int(position)
        result[key] = round(ordered[i] + (ordered[math.ceil(position)] - ordered[i]) * (position - i), 4)
    return result


FRAME_MS = 20
HISTORY_FRAMES = 200
TAIL_REASONS = {"released_far_field_tail", "released_utterance_relative_drop"}
DEAD_FALLBACK = "reference_dead_fallback"
NOISE_FALLBACK = "reference_noise_fallback"
PRIMARY_SILENT = "primary_silent"
FALLBACK_REASONS = {"reference_stale_fallback", DEAD_FALLBACK, NOISE_FALLBACK}
REJECTION_REASONS = {*TAIL_REASONS, *FALLBACK_REASONS, "rejected_far_field_onset"}
REFERENCE_DEAD_DBFS = -96.0
REFERENCE_RECOVERY_DBFS = -90.0
REFERENCE_CONFIRM_FRAMES = 3


@dataclass(frozen=True)
class GateSettings:
    gate_enabled: bool = True
    stop_guard_enabled: bool = True
    onset_delta_db: float = 18.0
    continue_delta_db: float = 6.0
    hangover_ms: int = 0
    stop_guard_hold_ms: int = 400
    lag_search_range_ms: tuple[int, int] = (-160, 40)
    min_primary_dbfs: float = -55.0
    reference_stale_ms: int = 300
    lag_min_corr: float = .45
    sidechain_only: bool = True
    active_drop_db: float | None = 14.0
    min_peak_frames: int = 20
    onset_confirm_frames: int = 2
    onset_idle_margin_db: float | None = 18.0
    active_drop_grace_ms: int | None = 140
    onset_max_drop_db: float | None = 6.0
    long_utterance_after_ms: int = 1080
    stop_guard_onset_delta_db: float = 10.0
    onset_weak_delta_db: float | None = 14.0
    onset_impulse_rise_db: float = 30.0
    version: str = "v2"
    acoustic_floor_frames: int = 400
    electronic_floor_margin_db: float = 6.0
    electronic_floor_mismatch_db: float = 20.0
    airborne_lift_db: float = 8.0
    gated_airborne_bias_limit_db: float = 14.0
    gated_guard_margin_db: float = 10.0
    anchor_guard_slack_db: float = 8.0
    weak_reference_lift_db: float = 14.0
    weak_primary_max_dbfs: float = -36.0
    strong_onset_raw_db: float = 8.0
    onset_support_ms: int = 120
    supported_onset_raw_db: float = 0.0
    gated_relative_tail: bool = False
    gated_onset_floor_margin_db: float = 12.0
    gated_onset_opening_ms: int = 200
    gated_onset_delta_db: float = 8.0
    gated_onset_min_raw_db: float = -2.0
    linear_onset_db: float = 2.5
    linear_continue_db: float = 1.5
    linear_stop_db: float = 4.0
    linear_idle_margin_db: float = 6.0
    linear_min_dbfs: float = -60.0
    linear_clear_lift_db: float = 14.0
    linear_min_peak_frames: int = 24
    linear_active_drop_db: float = 16.0
    linear_room_window_ms: int = 1500
    linear_room_margin_db: float = 6.0
    linear_matched_ms: int = 160

    @classmethod
    def v1(cls, *, gate_enabled=True, stop_guard_enabled=True):
        return cls(gate_enabled=gate_enabled, stop_guard_enabled=stop_guard_enabled, version="v1",
                   onset_delta_db=10, onset_confirm_frames=1, onset_idle_margin_db=None,
                   onset_max_drop_db=None, onset_weak_delta_db=None, active_drop_db=None,
                   min_peak_frames=4, hangover_ms=60, active_drop_grace_ms=None,
                   long_utterance_after_ms=0)

    def report(self):
        return asdict(self)

    @classmethod
    def v3(cls, *, gate_enabled=True, stop_guard_enabled=True):
        return cls(gate_enabled=gate_enabled, stop_guard_enabled=stop_guard_enabled, version="v3",
                   gated_relative_tail=True, lag_search_range_ms=(-160, 160))


def _correlation(pairs, min_pairs=65):
    if len(pairs) < min_pairs:
        return -1.0
    n = len(pairs)
    left, right = zip(*pairs)
    lmean, rmean = sum(left) / n, sum(right) / n
    var_l = sum((x - lmean) ** 2 for x in left)
    var_r = sum((x - rmean) ** 2 for x in right)
    if min(var_l, var_r) < 9 * n:
        return -1.0
    return sum((x - lmean) * (y - rmean) for x, y in pairs) / math.sqrt(var_l * var_r)


def _round(value):
    return None if value is None else round(value, 3)


def _quantile(values, q):
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lower = int(pos)
    return ordered[lower] + (pos - lower) * (ordered[math.ceil(pos)] - ordered[lower])


def _clipped(pcm):
    return any(sample in (-32768, 32767) for sample in samples_of(pcm))


def _window_power_db(frames, end, duration):
    """Mean power over the shared past, including fractional edge packets."""
    power = weight = 0.
    for frame in reversed(frames):
        stamp, level = frame[:2]
        if stamp <= end - duration:
            break
        overlap = min(stamp, end) - max(stamp - FRAME_MS, end - duration)
        if overlap > 0:
            power += overlap * 10 ** (level / 10)
            weight += overlap
    return 10 * math.log10(power / weight) if weight else None


class _AcousticCalibration:
    """Estimate individual electrical floors and an airborne gain difference."""

    def __init__(self, settings, *, reference_restored=False):
        self.settings = settings
        # A newly live reference can jump in gain while the main is quiet.
        # Gather the usual minimum peak history before inferring a hardware gate.
        self.floor_warmup = settings.min_peak_frames if reference_restored else 0
        self.levels_l = deque(maxlen=settings.acoustic_floor_frames)
        self.levels_r = deque(maxlen=settings.acoustic_floor_frames)
        self.ambient = deque(maxlen=120)
        self.near = deque(maxlen=80)
        self.room_ratios = deque(maxlen=HISTORY_FRAMES)
        self.room_gain = self.last_pair_end = None
        self.floor_l = self.floor_r = self.offset = None
        self.source = "estimating_floors"
        self.state = "unavailable"
        self.gated = False
        self.frames = 0

    def observe(self, level, ref, raw, compatibility_offset):
        self.levels_l.append(level)
        self.levels_r.append(ref)
        self.frames += 1
        if self.frames <= 10 or self.frames % 10 == 0:
            floor_l = _quantile(self.levels_l, .10)
            floor_r = _quantile(self.levels_r, .10)
            if self.gated:
                # A continuous signal can occupy the entire rolling window.
                # Keep the already observed electrical floors in that case.
                self.floor_l = min(self.floor_l, floor_l)
                self.floor_r = min(self.floor_r, floor_r)
            else:
                self.floor_l, self.floor_r = floor_l, floor_r
        spec = self.settings
        # A low-gain linear mic may be far quieter than the reference.
        # Require a *plateau* at the bottom, not just a low absolute level.
        if self.frames >= self.floor_warmup and self.frames % 10 == 0 and not self.gated:
            self.gated = (
                self.floor_l <= spec.min_primary_dbfs - spec.electronic_floor_margin_db
                and self.floor_r - self.floor_l >= spec.electronic_floor_mismatch_db
                and _quantile(self.levels_l, .5) - self.floor_l <= spec.linear_onset_db
            )
        lift_l, lift_r = level - self.floor_l, ref - self.floor_r
        if lift_l >= spec.airborne_lift_db and lift_r >= spec.airborne_lift_db:
            self.state = "coactive_air"
            if raw <= 0 and level >= spec.min_primary_dbfs:
                self.ambient.append(raw)
        elif lift_l >= spec.airborne_lift_db:
            self.state = "primary_rise"
        elif lift_r >= spec.airborne_lift_db:
            self.state = "reference_rise"
        else:
            self.state = "circuit_floor"

        if not self.gated:
            self.offset = compatibility_offset
            self.source = "stable_background" if self.offset is not None else "estimating_floors"
            return (raw - self.offset if self.offset is not None else None), None

        if len(self.ambient) >= 10:
            self.offset = max(-spec.gated_airborne_bias_limit_db, _quantile(self.ambient, .50))
            self.source = "coactive_air"
        else:
            self.offset = -spec.gated_airborne_bias_limit_db
            self.source = "bounded_prior"
        calibrated = raw - self.offset
        local = (lift_l - max(0, lift_r)
                 if level <= spec.weak_primary_max_dbfs and lift_r <= spec.weak_reference_lift_db else None)
        return calibrated, local

    def observe_room(self, end, difference):
        # Far-field power adds to both channels. A foreground talker mainly
        # raises the ratio. Estimate the lower quartile, not the loudest voice.
        if self.last_pair_end is not None and end <= self.last_pair_end:
            return self.room_gain
        self.last_pair_end = end
        self.room_ratios.append(difference)
        self.room_gain = _quantile(self.room_ratios, .25)
        return self.room_gain

    @property
    def anchor(self):
        return _quantile(self.near, .75) if len(self.near) >= 6 else None

    def snapshot(self):
        return {"floor_l_dbfs": _round(self.floor_l), "floor_r_dbfs": _round(self.floor_r),
                "acoustic_offset_db": _round(self.offset), "g_offset_source": self.source,
                "calibration_state": self.state, "near_field_anchor_de_db": _round(self.anchor),
                "room_gain_db": _round(self.room_gain), "room_samples": len(self.room_ratios),
                "electronic_gate_detected": self.gated}


class DualMicGateVAD:
    """Prepare the stop guard before SDK feed, then wrap exactly one VAD vote."""

    def __init__(self, base_vad, settings=None, *, new_webrtc_vad=None):
        self.base_vad = base_vad
        self._new_webrtc_vad = new_webrtc_vad
        self.settings = settings or GateSettings()
        self.acoustics = _AcousticCalibration(self.settings) if self.settings.version == "v3" else None
        self.primary = deque(maxlen=HISTORY_FRAMES)
        self.reference = deque(maxlen=HISTORY_FRAMES + 10)
        self.idle = deque(maxlen=120)
        self.idle_primary = deque(maxlen=120)
        self.utterance_de_levels = deque(maxlen=40)
        self.offset = self.lag = self.corr = None
        self._lag_estimate = None
        self._last_estimate = None
        self._tentative_lag = self._last_tentative_estimate = None
        self._last_calibration = None
        self._last_reference_ms = None
        self._last_reference_stamp = None
        self._reference_ended = False
        self._reference_dead = False
        self._reference_level_run = 0
        self._primary_levels = deque(maxlen=self.utterance_de_levels.maxlen)
        self._primary_zero_run = self._recovery_run = 0
        self._recovering = False
        self._noise_only = False
        self._ref_p90 = self._health_corr = None
        self._epoch = None
        self._frame = None
        self._gate_active = False
        self._active_since = 0
        self._onset_run = 0
        self._onset_peak = -math.inf
        self._onset_support_until = -math.inf
        self._last_electronic_floor_ms = -math.inf
        self._hangover_until = self._relative_until = self._stop_until = -math.inf
        self.stop_inhibited = False
        self._previous_reason = self._previous_fallback = None
        self._pending_events = []
        self._counts = Counter()
        self._deltas = []

    @property
    def description(self):
        return getattr(self.base_vad, "description", None)

    def push_reference(self, pcm, stamp, arrival_ms):
        if self._reference_ended or stamp is None:
            return
        if self._last_reference_stamp is not None and stamp <= self._last_reference_stamp:
            return
        self._last_reference_ms = arrival_ms
        self._last_reference_stamp = stamp
        level = rms_dbfs(pcm)
        if self._reference_dead:
            self._reference_level_run = self._reference_level_run + 1 if level > REFERENCE_RECOVERY_DBFS else 0
            if self._reference_level_run < REFERENCE_CONFIRM_FRAMES:
                return
            self._set_reference_dead(False)
        elif level <= REFERENCE_DEAD_DBFS:
            self._reference_level_run += 1
            if self._reference_level_run >= REFERENCE_CONFIRM_FRAMES:
                self._set_reference_dead(True)
            return
        self._reference_level_run = 0
        self.reference.append((stamp, level, self.acoustics is not None and _clipped(pcm)))

    def _set_reference_dead(self, dead):
        self._reference_dead = dead
        self._reference_level_run = 0
        self._noise_only = False
        self._reset_calibration()
        self._pending_events.append(("dual_mic.reference_dead", {"dead": dead,
            "reason": DEAD_FALLBACK if dead else "reference_dead_recovered"}))

    def _reset_calibration(self, *, keep_latest=False, reference_restored=False):
        """Forget the old input path, without touching the SDK stream or its pre-roll."""
        latest = self.reference[-1] if keep_latest and self.reference else None
        self.reference.clear()
        if latest is not None:
            self.reference.append(latest)
        self.primary.clear()
        self.idle.clear()
        self.idle_primary.clear()
        self.utterance_de_levels.clear()
        self._primary_levels.clear()
        self.offset = self.lag = self.corr = self._epoch = None
        self._lag_estimate = self._last_estimate = self._last_calibration = None
        self._tentative_lag = self._last_tentative_estimate = None
        self._ref_p90 = self._health_corr = None
        self._onset_run = 0
        self._onset_peak = self._hangover_until = self._relative_until = -math.inf
        self._onset_support_until = self._last_electronic_floor_ms = -math.inf
        if self.acoustics is not None:
            self.acoustics = _AcousticCalibration(self.settings, reference_restored=reference_restored)
        if reference_restored and self._new_webrtc_vad is not None:
            # Drop WebRTC's single-channel background history. The SDK still
            # owns its pre-roll, current utterance, and independent stop stream.
            self.base_vad = self._new_webrtc_vad()
        self._set_stop(False)

    def _primary_silent(self, level):
        # A few nonzero packets during unmute need not be a stable input.
        # Keep feeding the SDK and stop detector throughout reacquisition.
        if self._primary_zero_run >= REFERENCE_CONFIRM_FRAMES:
            self._recovery_run = self._recovery_run + 1 if level > REFERENCE_RECOVERY_DBFS else 0
            if self._recovery_run * FRAME_MS < self.settings.linear_matched_ms:
                return True
            self._reset_calibration(keep_latest=True)
            self._primary_zero_run = self._recovery_run = 0
            self._recovering = bool(self.settings.linear_room_window_ms)
            self._counts["primary_recalibrations"] += 1
            self._pending_events.append(("dual_mic.primary_silence", {"silent": False}))
        self._primary_zero_run = self._primary_zero_run + 1 if level <= REFERENCE_DEAD_DBFS else 0
        if self._primary_zero_run == REFERENCE_CONFIRM_FRAMES:
            self._reset_calibration()
            self._pending_events.append(("dual_mic.primary_silence", {"silent": True}))
        return bool(self._primary_zero_run)

    def _check_reference(self, stamp):
        """Assess the trailing 1.5 s. Quiet on both sides is not evidence of a fault."""
        spec = self.settings
        frames = spec.linear_room_window_ms // FRAME_MS
        if not frames or len(self.primary) < frames or self._counts["evaluated_frames"] % 10:
            return
        # Compare only received audio. A quiet but correlated reference is useful.
        start = stamp - frames * FRAME_MS
        right = {round((t - stamp) / FRAME_MS): v for t, v, _ in self.reference if start < t <= stamp}
        if len(right) < frames - 10:
            return
        self._recovering = False
        self._health_corr = None
        self._ref_p90 = _quantile(right.values(), .9)
        if self._ref_p90 > spec.linear_min_dbfs + spec.linear_room_margin_db:
            noise = False
        else:
            left = [(round((t - stamp) / FRAME_MS), v) for t, v in self.primary if t > start]
            if len(left) < frames - 10:
                return
            # One isolated transient cannot establish that the room track
            # is missing a sound. Require sustained primary activity.
            active = sum(v >= spec.linear_min_dbfs for _, v in left)
            if active < spec.min_peak_frames:
                return
            lo, hi = spec.lag_search_range_ms
            self._health_corr = max(
                _correlation([(v, right[i + j]) for i, v in left if i + j in right])
                for j in range(lo // FRAME_MS, hi // FRAME_MS + 1)
            )
            dynamic = self._ref_p90 - _quantile(right.values(), .1)
            if self._health_corr == -1.0:  # no measurable envelope variance
                self._health_corr = None
            correlated = self._health_corr is not None and self._health_corr >= spec.lag_min_corr
            if correlated and (not self._noise_only or dynamic >= spec.airborne_lift_db):
                noise = False
            elif (not correlated
                  and self._ref_p90 <= spec.linear_min_dbfs
                  and dynamic < spec.airborne_lift_db
                  and _quantile([v for _, v in left], .9) - self._ref_p90 >= spec.linear_clear_lift_db):
                noise = True
            else:
                return
        if noise != self._noise_only:
            self._noise_only = noise
            self._counts["reference_noise_episodes"] += int(noise)
            self._pending_events.append(("dual_mic.reference_noise", {
                "noise_only": noise, "reference_p90_dbfs": _round(self._ref_p90),
                "reference_envelope_corr": _round(self._health_corr)}))
            self._reset_calibration(keep_latest=True, reference_restored=not noise)

    def reference_ended(self):
        self._reference_ended = True
        self._set_stop(False)
        if self._previous_fallback != "reference_track_ended":
            self._previous_fallback = "reference_track_ended"
            self._pending_events.append(("dual_mic.reference_stale", {
                "stale": True, "reference_status": self._previous_fallback,
                "reason": "reference_stale_fallback"}))
        return self.finish_frame()[1]

    def _estimate_lag(self, stamp):
        # A short command can finish before the usual lag estimate is ready.
        # Use stronger evidence for a provisional linear-microphone estimate.
        early = (self.acoustics is not None and not self.acoustics.gated and self.lag is None
                 and len(self.primary) < 75
                 and self.acoustics.floor_l is not None
                 and self.acoustics.floor_l > self.settings.min_primary_dbfs - self.settings.electronic_floor_margin_db)
        min_frames, interval = (20, 100) if early else (75, 2000)
        last_estimate = self._last_tentative_estimate if early else self._last_estimate
        if len(self.primary) < min_frames or (last_estimate is not None and stamp - last_estimate < interval):
            return
        if early:
            self._last_tentative_estimate = stamp
        else:
            self._last_estimate = stamp
        index = lambda t: round((t - self._epoch) / FRAME_MS)
        right = {index(t): rms for t, rms, _ in self.reference if t <= stamp + .001}
        left = [(index(t), rms) for t, rms in self.primary]
        lo, hi = self.settings.lag_search_range_ms
        scores = [(_correlation([(x, right[i + step]) for i, x in left if i + step in right],
                                18 if early else 65), step)
                  for step in range(lo // FRAME_MS, hi // FRAME_MS + 1)]
        corr, best = max(scores, key=lambda entry: (entry[0], -abs(entry[1])))
        if corr < (max(.75, self.settings.lag_min_corr) if early else self.settings.lag_min_corr):
            return
        if self.acoustics is not None and not self.acoustics.gated:
            # Refine the peak of envelope correlation between adjacent bins.
            i = best - lo // FRAME_MS
            if 0 < i < len(scores) - 1:
                a, b = scores[i - 1][0], scores[i + 1][0]
                curvature = 2 * corr - a - b
                if curvature > 0:
                    best += (b - a) / (2 * curvature)
        if early:
            self._tentative_lag = best * FRAME_MS
            return
        self.corr = corr
        self._lag_estimate = best if self._lag_estimate is None else .6 * self._lag_estimate + .4 * best
        self.lag = round(self._lag_estimate) * FRAME_MS

    def _aligned_reference(self, stamp, *, linear=False):
        # Frames can have a fractional track-origin offset. Match to the nearest
        # 20 ms bin with a half-frame tolerance, always clipped at primary time.
        stamps = [time for time, _, _ in self.reference]
        lag = self.lag if self.lag is not None else self._tentative_lag
        if linear and lag is not None and lag <= 0:
            target = stamp + lag
            index = bisect_right(stamps, min(stamp, target + FRAME_MS / 2) + .001) - 1
            if index >= 0 and abs(stamps[index] - target) <= FRAME_MS / 2:
                _, level, clipped = self.reference[index]
                return level, clipped, "linear_matched"
        if self.lag is None:
            lo, hi, mode = -100, 0, "causal_unlocked"
        elif self.lag > 0:
            lo, hi, mode = -20, 0, "positive_lag_latest_available"
        else:
            lo, hi, mode = self.lag - 20, min(self.lag + 20, 0), "causal_aligned"
        first = bisect_right(stamps, stamp + lo - 9.999)
        last = bisect_right(stamps, min(stamp, stamp + hi + 9.999) + .001)
        if first >= last:
            return None, False, mode
        if self.lag is not None and self.lag > 0:
            _, level, clipped = self.reference[last - 1]
        else:
            _, level, clipped = max((self.reference[i] for i in range(first, last)), key=lambda row: row[1])
        return level, clipped, mode

    def _add_background(self, raw, level, quantile):
        self.idle.append(raw)
        self.idle_primary.append(level)
        self.offset = _quantile(self.idle, quantile)

    def _onset_bounds(self, linear):
        idle = _quantile(self.idle_primary, .50) if self.idle_primary else None
        minimum = self.settings.linear_min_dbfs if linear else self.settings.min_primary_dbfs
        margin = self.settings.linear_idle_margin_db if linear else self.settings.onset_idle_margin_db
        floor = max(minimum, idle + margin) if idle is not None and margin is not None else minimum
        return idle, floor

    @property
    def _room_lag(self):
        if self._lag_estimate is None:
            return self.lag if self.lag is not None else self._tentative_lag
        return self._lag_estimate * FRAME_MS

    def _room_evidence(self, stamp, level, ready, idle):
        """Predict room level in primary dBFS from already received packets."""
        spec = self.settings
        if not spec.linear_room_window_ms:
            return None, None, False, None
        room = [f for f in self.reference if stamp - spec.linear_room_window_ms < f[0] <= stamp + .001]
        if not room:
            return None, None, False, None
        peak = _quantile([f[1] for f in room], .95)
        # Both signs use the same overlap. Never hold the main stream waiting
        # for future reference packets, even when the reference arrives late.
        lag = self._room_lag or 0.
        end = min(stamp, room[-1][0] - lag)
        primary = _window_power_db(self.primary, end, spec.linear_matched_ms)
        reference = _window_power_db(room, end + lag, spec.linear_matched_ms)
        if primary is None or reference is None:
            return peak, None, level < peak, None
        difference = primary - reference
        gain = self.acoustics.observe_room(end, difference)
        # Before any usable idle history the first word might itself be the
        # entire calibration sample. Do not fit an onset floor to that word.
        if not ready:
            return peak, difference, level < peak, None
        # Limit the room prediction when the reference also hears the talker.
        lift = spec.linear_clear_lift_db
        predicted = min(peak + gain, idle + lift)
        floor = predicted + lift
        supported = (self._room_lag is not None and primary >= idle + lift
                     and difference >= max(gain, self.offset) + spec.linear_room_margin_db)
        return floor, difference, level < floor and not supported, stamp - end if supported else None

    def _set_stop(self, inhibited):
        if self.stop_inhibited != inhibited:
            self.stop_inhibited = inhibited
            self._pending_events.append(("dual_mic.stop_guard", {"inhibited": inhibited}))

    def prepare_primary(self, pcm, stamp, arrival_ms):
        """Consume metadata only. Never queue primary PCM for reference packets."""
        audio_ms = self._counts["evaluated_frames"] * FRAME_MS
        level = rms_dbfs(pcm)
        ref = raw = delta = None
        local = None
        reference_clipped = False
        fallback = None
        mode = "unavailable"
        old_lag = self.lag
        old_source = self.acoustics.source if self.acoustics is not None else None
        if self.acoustics is not None and self._primary_silent(level):
            fallback = PRIMARY_SILENT
        elif self._reference_ended:
            fallback = "reference_track_ended"
        elif self._reference_dead:
            fallback = DEAD_FALLBACK
        elif stamp is None:
            fallback = "missing_primary_timestamp"
        elif (not self.reference or arrival_ms - self._last_reference_ms > self.settings.reference_stale_ms
              or stamp - self.reference[-1][0] > self.settings.reference_stale_ms):
            fallback = "reference_packet_timeout" if self.reference else "waiting_for_reference"
        else:
            if self._epoch is None:
                self._epoch = stamp
            self.primary.append((stamp, level))
            if self.acoustics is not None:
                self._check_reference(stamp)
            if self._noise_only:
                fallback = NOISE_FALLBACK
                ref = self.reference[-1][1] if self.reference else None
            else:
                self._estimate_lag(stamp)
                ref, reference_clipped, mode = self._aligned_reference(stamp)
            if fallback is None and ref is None:
                fallback = "no_causal_reference_frame"
            if fallback is None:
                raw = level - ref
                if self.acoustics is not None:
                    delta, local = self.acoustics.observe(level, ref, raw, self.offset)
                if self.acoustics is None or self.acoustics.gated:
                    if (self.offset is None or level < self.settings.min_primary_dbfs
                            or raw - self.offset < self.settings.continue_delta_db):
                        self._add_background(raw, level, .25)
                if self.acoustics is None:
                    delta = raw - self.offset
                elif not self.acoustics.gated:
                    ref, reference_clipped, mode = self._aligned_reference(stamp, linear=True)
                    raw = level - ref
                    delta = raw - self.offset if self.offset is not None else None
        gated_floor = self.acoustics is not None and self.acoustics.gated
        linear = self.acoustics is not None and not gated_floor
        ready = not self._recovering and fallback is None and delta is not None and len(self.idle) >= 10
        decision_delta = max(delta, local) if local is not None else delta
        acoustic_bias = self.acoustics.offset if self.acoustics is not None else self.offset
        idle_primary, onset_floor = self._onset_bounds(linear)
        room_floor = matched_delta = matched_age = None
        self._room_rejected = False
        if linear and fallback is None and not self._recovering:
            room_floor, matched_delta, self._room_rejected, matched_age = self._room_evidence(
                stamp, level, ready, idle_primary)
        # Keep the original urgent path independent of the ASR onset confirmation
        # and the more selective utterance-relative tail.
        guard_onset = (ready and delta >= self.settings.stop_guard_onset_delta_db
                       and level >= self.settings.min_primary_dbfs)
        sustain = ready and decision_delta >= self.settings.continue_delta_db
        guard_floor = self.settings.linear_stop_db if linear else None
        if linear:
            guard_onset = ready and not self._room_rejected and delta >= guard_floor and level >= onset_floor
            # A reference dip alone must not prolong a segment in primary silence.
            sustain = (ready and level >= self.settings.linear_min_dbfs
                       and decision_delta > self.settings.linear_continue_db)
        elif gated_floor and fallback is None:
            if level <= self.acoustics.floor_l + self.settings.gated_onset_floor_margin_db:
                self._last_electronic_floor_ms = audio_ms
            anchor = self.acoustics.anchor
            guard_floor = max(self.settings.gated_guard_margin_db,
                              (anchor - self.settings.anchor_guard_slack_db) if anchor is not None else -math.inf)
            guard_onset = guard_onset and raw >= guard_floor
            if guard_onset:
                self.acoustics.near.append(raw)
            if ready and raw >= self.settings.strong_onset_raw_db and level >= self.settings.min_primary_dbfs:
                self._onset_support_until = audio_ms + self.settings.onset_support_ms
        # A near-field first frame can open the guard even before WebRTC's
        # onset decision. Subsequent frames can extend it in an active segment.
        if not ready:
            self._stop_until = self._hangover_until = self._relative_until = -math.inf
            self._onset_support_until = -math.inf
            self._last_electronic_floor_ms = -math.inf
        elif guard_onset or (self.acoustics is None and self._gate_active and sustain and level >= self.settings.min_primary_dbfs):
            self._stop_until = audio_ms + self.settings.stop_guard_hold_ms
        if matched_age is not None:
            # Aligned near speech may already have ended on the main channel.
            # Credit the original acoustic time, never extend the hold by the lag.
            self._stop_until = max(self._stop_until, audio_ms - matched_age + self.settings.stop_guard_hold_ms)
        self._set_stop(self.settings.stop_guard_enabled and ready and audio_ms >= self._stop_until)
        if self.acoustics is not None and guard_onset:
            self.acoustics.state = "near_evidence"
        source_changed = self.acoustics is not None and self.acoustics.source != old_source
        if ready and (old_lag != self.lag or source_changed or self._last_calibration is None or (
                audio_ms - self._last_calibration[0] >= 1000 and
                abs(acoustic_bias - self._last_calibration[1]) > 2)):
            self._last_calibration = (audio_ms, acoustic_bias)
            self._pending_events.append(("dual_mic.calibration", {
                "lag_corr": _round(self.corr), "idle_frames": len(self.idle)}))
        if fallback != self._previous_fallback:
            if (fallback not in (DEAD_FALLBACK, NOISE_FALLBACK, PRIMARY_SILENT)
                    and (fallback or self._previous_fallback not in (NOISE_FALLBACK, PRIMARY_SILENT))):
                self._pending_events.append(("dual_mic.reference_stale", {"stale": fallback is not None,
                                                                          "reference_status": fallback}))
            self._previous_fallback = fallback
        self._frame = {"audio_ms": audio_ms, "rms_l_dbfs": level, "rms_r_aligned_dbfs": ref,
                       "raw_de_db": _round(raw), "g_offset_db": _round(acoustic_bias), "cal_de_db": _round(delta),
                       "lag_ms": self.lag, "stop_inhibited": self.stop_inhibited, "alignment_mode": mode,
                       "reference_status": fallback, "base_vad": None, "gate_speech": None, "reason": None,
                       "utterance_peak_de_db": None, "effective_continue_raw_de_db": None,
                       "idle_primary_dbfs": _round(idle_primary), "onset_run_frames": 0,
                       "onset_floor_dbfs": _round(onset_floor) if ready else None}
        if self.acoustics is not None:
            support = (gated_floor and ready and audio_ms < self._onset_support_until
                       and raw >= self.settings.supported_onset_raw_db)
            self._frame.update(self.acoustics.snapshot(), gate_version="v3", decision_delta_db=_round(decision_delta),
                               reference_noise_only=self._noise_only, primary_silent=fallback == PRIMARY_SILENT,
                               primary_recalibrating=self._recovering,
                               reference_p90_dbfs=_round(self._ref_p90),
                               reference_envelope_corr=_round(self._health_corr),
                               room_lag_ms=_round(self._room_lag) if linear else None,
                               room_floor_dbfs=_round(room_floor), matched_de_db=_round(matched_delta),
                               room_rejected=self._room_rejected, matched_near_age_ms=_round(matched_age),
                               gate_mode=fallback or ("linear" if linear else "electronic_gated"),
                               legacy_idle_offset_db=_round(self.offset), stop_guard_threshold_de_db=_round(guard_floor),
                               near_onset_support=support,
                               recent_electronic_floor=(gated_floor and ready and
                                   audio_ms - self._last_electronic_floor_ms < self.settings.gated_onset_opening_ms),
                               stop_guard_reason=("reference_unavailable" if fallback else
                                                  "near_field_refresh" if guard_onset else
                                                  "matched_near_field" if matched_age is not None else
                                                  "blocked_no_near_evidence" if self.stop_inhibited else "hold_or_calibrating"))
        self._raw, self._delta, self._sustain, self._ready = raw, decision_delta, sustain, ready
        self._linear, self._onset_floor, self._idle_primary = linear, onset_floor, idle_primary
        self._reference_clipped = reference_clipped

    def set_active(self, active):
        if active != self._gate_active:
            self._onset_run = 0
            self._onset_peak = -math.inf
            if active and self._frame is not None:
                self._active_since = self._frame["audio_ms"]
            else:
                self.utterance_de_levels.clear()
                self._primary_levels.clear()
                self._relative_until = -math.inf
        self._gate_active = active
        if hasattr(self.base_vad, "set_active"):
            self.base_vad.set_active(active)

    def is_speech(self, pcm, sample_rate):
        base = bool(self.base_vad.is_speech(pcm, sample_rate))
        frame = self._frame
        if frame is None:
            return base
        settings = self.settings
        peak = effective = None
        relative_tail = False
        if self._ready:
            bias = self.acoustics.offset if self.acoustics is not None else self.offset
            effective = bias + (settings.linear_continue_db if self._linear else settings.continue_delta_db)
            peak_frames = settings.linear_min_peak_frames if self._linear else settings.min_peak_frames
            drop = settings.linear_active_drop_db if self._linear else settings.active_drop_db
            if (self._gate_active and settings.active_drop_db is not None
                    and len(self.utterance_de_levels) >= peak_frames):
                peak = _quantile(self.utterance_de_levels, .75)
                relative = peak - drop
                # A long utterance has already established its own near-field
                # envelope. Preserve its bounded release while the primary
                # still has acoustic energy above the electronic floor.
                relative_tail = (settings.gated_relative_tail and self.acoustics is not None
                                 and self.acoustics.gated and settings.active_drop_grace_ms is not None
                                 and frame["audio_ms"] - self._active_since >= settings.long_utterance_after_ms
                                 and frame["rms_l_dbfs"] >= max(settings.min_primary_dbfs,
                                     self.acoustics.floor_l + (settings.onset_idle_margin_db or settings.airborne_lift_db)))
                effective = relative if relative_tail else max(effective, relative)
        speech = base
        reason = "base_vad_quiet"
        if frame["reference_status"]:
            self.utterance_de_levels.clear()
            status = frame["reference_status"]
            reason = status if status in (DEAD_FALLBACK, NOISE_FALLBACK, PRIMARY_SILENT) else "reference_stale_fallback"
            # Primary-only tail. Never use a faulty reference for onset or stop.
            if status == NOISE_FALLBACK and base and self._gate_active and settings.active_drop_db is not None:
                level = frame["rms_l_dbfs"]
                # Require a full rolling window without the second mic's evidence.
                if len(self._primary_levels) == self._primary_levels.maxlen:
                    speech = level >= _quantile(self._primary_levels, .75) - settings.active_drop_db
                if speech:
                    self._primary_levels.append(level)
                frame["primary_tail_released"] = not speech
        elif self._room_rejected and not self._gate_active:
            # Once the SDK has opened a segment, keep the original voice-tail
            # rules. A loud reference must not trim a quiet final syllable.
            self._onset_run = 0
            self._onset_peak = -math.inf
            if base:
                speech, reason = False, "rejected_far_field_onset"
                self._counts["room_rejected_frames"] += 1
            elif not self._ready:
                reason = "calibrating_idle"
        elif not self._ready:
            reason = "calibrating_idle"
        elif not self._gate_active:
            level = frame["rms_l_dbfs"]
            onset_delta = settings.linear_onset_db if self._linear else settings.onset_delta_db
            impulse_sensitive = not self._linear
            if impulse_sensitive and settings.onset_weak_delta_db is not None:
                impulse_sensitive = (max(self._onset_peak, level) - self._idle_primary >= settings.onset_impulse_rise_db)
                if not impulse_sensitive:
                    onset_delta = settings.onset_weak_delta_db
            supported = frame.get("near_onset_support", False)
            if self._linear:
                # Strong primary speech can have little advantage over the room
                # microphone. It still has to exceed the calibrated background.
                supported = self._delta >= 0 and level >= self._idle_primary + settings.linear_clear_lift_db
            if frame.get("recent_electronic_floor") and settings.onset_weak_delta_db is not None:
                # Opening a hardware gate produces a steep edge even for speech.
                # Relax the impulse rule briefly while still requiring acoustic contrast.
                impulse_sensitive = False
                onset_delta = settings.onset_weak_delta_db
                supported |= (self._raw >= settings.gated_onset_min_raw_db
                              and self._delta >= settings.gated_onset_delta_db)
            if (supported or self._delta >= onset_delta) and level >= self._onset_floor:
                if (not supported and impulse_sensitive and settings.onset_max_drop_db is not None
                        and level < self._onset_peak - settings.onset_max_drop_db):
                    self._onset_run = 0
                    self._onset_peak = -math.inf
                self._onset_run += 1
                self._onset_peak = max(self._onset_peak, level)
                speech = base and (self._linear or self._onset_run >= settings.onset_confirm_frames)
                if base:
                    reason = "near_field_pass" if speech else "confirming_near_field_onset"
                    if speech and supported:
                        reason = "near_field_supported_onset"
                if speech:
                    self._hangover_until = frame["audio_ms"] + settings.hangover_ms
            else:
                self._onset_run = 0
                self._onset_peak = -math.inf
                if base:
                    speech, reason = False, "rejected_far_field_onset"
        elif base:
            now = frame["audio_ms"]
            sustain = self._sustain or relative_tail
            if sustain and (peak is None or self._raw >= effective):
                if settings.active_drop_db is not None:
                    self.utterance_de_levels.append(self._raw)
                self._hangover_until = now + settings.hangover_ms
                hold = settings.hangover_ms
                if settings.active_drop_grace_ms is not None and now - self._active_since >= settings.long_utterance_after_ms:
                    hold = settings.active_drop_grace_ms
                self._relative_until = now + hold
                reason = "near_field_pass"
            elif sustain and peak is not None and now <= self._relative_until:
                reason = "near_field_hangover"
            elif now <= self._hangover_until:
                reason = "near_field_hangover"
            else:
                speech = False
                reason = "released_utterance_relative_drop" if sustain else "released_far_field_tail"
        if not self._ready:
            self._onset_run = 0
            self._onset_peak = -math.inf
        if (self._linear and self._raw is not None and not base and not self._reference_clipped
                and frame["rms_l_dbfs"] > REFERENCE_DEAD_DBFS and not _clipped(pcm)):
            # The current VAD vote only calibrates subsequent packets.
            self._add_background(self._raw, frame["rms_l_dbfs"], .50)
        frame.update(base_vad=base, gate_speech=speech, reason=reason, utterance_peak_de_db=_round(peak),
                     effective_continue_raw_de_db=_round(effective), onset_run_frames=self._onset_run)
        if self.acoustics is not None:
            frame["gated_relative_tail_supported"] = relative_tail
        self._counts["evaluated_frames"] += 1
        self._counts["base_vad_speech_frames"] += base
        self._counts["dual_gate_accepted_frames"] += speech
        self._counts["stop_guard_inhibited_frames"] += self.stop_inhibited
        self._counts["reference_fallback_frames"] += reason in FALLBACK_REASONS
        if frame["cal_de_db"] is not None:
            self._deltas.append(frame["cal_de_db"])
        if reason in REJECTION_REASONS:
            self._counts[f"{reason}_frames"] += 1
        if reason != self._previous_reason and (reason in REJECTION_REASONS or self._previous_reason in REJECTION_REASONS):
            if reason in TAIL_REASONS and self._previous_reason not in TAIL_REASONS:
                self._counts["early_tail_release_count"] += 1
            if reason == "released_utterance_relative_drop":
                self._counts["active_drop_release_count"] += 1
            if reason == "rejected_far_field_onset":
                self._counts["rejected_far_field_onset_bursts"] += 1
            self._pending_events.append(("dual_mic.gate_transition", {"previous_reason": self._previous_reason}))
        self._previous_reason = reason
        return speech

    def finish_frame(self):
        """Return the just-fed frame and discrete events for the Demo logger."""
        frame, self._frame = self._frame, None
        snapshot = frame or {"audio_ms": self._counts["evaluated_frames"] * FRAME_MS,
                             "cal_de_db": None, "g_offset_db": _round(self.offset),
                             "lag_ms": self.lag, "stop_inhibited": self.stop_inhibited}
        if frame is None and self.acoustics is not None:
            snapshot.update(self.acoustics.snapshot(), gate_version="v3",
                            g_offset_db=_round(self.acoustics.offset),
                            stop_guard_reason="reference_unavailable" if self._reference_ended else None)
        events = [{"type": kind, **snapshot, **data} for kind, data in self._pending_events]
        self._pending_events.clear()
        return frame, events

    def summary(self):
        keys = ("evaluated_frames", "base_vad_speech_frames", "dual_gate_accepted_frames",
                "rejected_far_field_onset_frames", "rejected_far_field_onset_bursts",
                "released_far_field_tail_frames", "released_utterance_relative_drop_frames",
                "early_tail_release_count", "active_drop_release_count",
                "stop_guard_inhibited_frames", "reference_fallback_frames", "reference_dead_fallback_frames")
        return {**{key: self._counts[key] for key in keys},
                "stop_guard_inhibited_ratio": round(self._counts["stop_guard_inhibited_frames"] /
                                                    max(self._counts["evaluated_frames"], 1), 4),
                "final_g_offset_db": _round(self.acoustics.offset if self.acoustics is not None else self.offset),
                "final_lag_ms": self.lag,
                "final_lag_corr": _round(self.corr), "cal_de_db": percentiles(self._deltas),
                **(dict(self.acoustics.snapshot(), gate_version="v3", gate=self.settings.report(),
                        room_lag_ms=_round(self._room_lag) if not self.acoustics.gated else None,
                        room_rejected_frames=self._counts["room_rejected_frames"],
                        reference_noise_episodes=self._counts["reference_noise_episodes"],
                        reference_noise_fallback_frames=self._counts["reference_noise_fallback_frames"],
                        primary_recalibrations=self._counts["primary_recalibrations"],
                        reference_noise_only=self._noise_only)
                   if self.acoustics is not None else {})}
