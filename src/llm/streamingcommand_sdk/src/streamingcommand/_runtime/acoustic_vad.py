"""Causal acoustic gate for onset and optional relative speech continuation."""
from __future__ import annotations

from array import array
from collections import deque
from dataclasses import asdict, dataclass
from itertools import islice
import math
import sys


def rms_dbfs(pcm16: bytes) -> float:
    """DC-removed RMS of little-endian signed PCM16, bounded at -100 dBFS."""
    values = array('h')
    values.frombytes(pcm16)
    if sys.byteorder != 'little':
        values.byteswap()
    if not values:
        return -100.0
    mean = sum(values) / len(values)
    energy = sum((value - mean) ** 2 for value in values) / len(values)
    return max(-100.0, 10 * math.log10(max(energy, 1e-12) / (32768.0 ** 2)))


@dataclass(frozen=True)
class AcousticGateConfig:
    onset_snr_db: float = 8.0
    continuation_snr_db: float = 3.0
    absolute_floor_dbfs: float = -80.0
    initial_noise_dbfs: float = -72.0
    noise_window_frames: int = 100  # 2 s of idle frames at 20 ms/frame
    minimum_noise_frames: int = 10
    noise_quantile: float = 0.20
    continuation_uses_raw_vad: bool = False
    passthrough_before_calibration: bool = False
    relative_drop_db: float | None = None
    sidechain_highpass_hz: float | None = None
    relative_confirm_frames: int = 16
    relative_long_turn_ms: int | None = 2200
    relative_idle_margin_db: float = 9.0
    relative_residual_onset: bool = False

    def __post_init__(self):
        """Reject inconsistent acoustic thresholds, calibration limits, or hysteresis settings."""
        if self.onset_snr_db < self.continuation_snr_db or self.continuation_snr_db < 0:
            raise ValueError('Require onset SNR >= continuation SNR >= 0')
        if not 0 <= self.noise_quantile <= 1:
            raise ValueError('Noise quantile must be between 0 and 1')
        if not 1 <= self.minimum_noise_frames <= self.noise_window_frames:
            raise ValueError('Noise window must cover minimum noise frames')
        if self.initial_noise_dbfs < -100 or self.absolute_floor_dbfs < -100:
            raise ValueError('PCM16 floors must be >= -100 dBFS')
        if self.relative_drop_db is not None and not 0 < self.relative_drop_db <= 40:
            raise ValueError('relative_drop_db must be in (0, 40]')
        if not 0 <= self.relative_confirm_frames <= 20:
            raise ValueError('relative_confirm_frames must be in [0, 20]')
        if self.relative_long_turn_ms is not None and self.relative_long_turn_ms < 20:
            raise ValueError('relative_long_turn_ms must be at least one 20 ms frame')
        if not 0 <= self.relative_idle_margin_db <= 20:
            raise ValueError('relative_idle_margin_db must be in [0, 20]')
        if self.sidechain_highpass_hz is not None and not 20 <= self.sidechain_highpass_hz <= 300:
            raise ValueError('sidechain_highpass_hz must be in [20, 300]')


DEFAULT_GATE_CONFIG = AcousticGateConfig(
    continuation_uses_raw_vad=True,
    passthrough_before_calibration=True,
    minimum_noise_frames=100,
)


def default_vad_settings(config=None):
    """JSON-compatible configuration snapshot shared with session recordings."""
    config = config or DEFAULT_GATE_CONFIG
    if config.relative_drop_db is not None:
        active_action = 'voiced_upper_quantile_and_noise_floor'
    else:
        active_action = 'raw_webrtc_vad_no_energy_gating' if config.continuation_uses_raw_vad else 'noise_floor'
    return {'base_vad': 'webrtcvad', 'mode': 2,
            'gate': 'adaptive_rms_onset', 'gate_config': asdict(config),
            'rms_reference': 'dc_removed_pcm16_dbfs',
            'noise_reference': 'past_idle_frames_lower_quantile',
            'margin_is_snr_proxy': True,
            'uncalibrated_action': ('raw_webrtc_vad_no_start_delay'
                if config.passthrough_before_calibration else 'past_noise_or_absolute_floor_no_start_delay'),
            'active_action': active_action, 'sidechain_only': True}


class _HighPass:
    """One-pole high-pass filter whose state advances on each received sample."""

    def __init__(self, cutoff):
        self.cutoff = cutoff
        self.sample_rate = None
        self.previous_input = self.previous_output = 0.

    def step(self, pcm, sample_rate):
        if self.sample_rate != sample_rate:
            self.sample_rate = sample_rate
            self.alpha = math.exp(-2 * math.pi * self.cutoff / sample_rate)
        source = array('h')
        source.frombytes(pcm)
        if sys.byteorder != 'little':
            source.byteswap()
        previous_input, previous_output = self.previous_input, self.previous_output
        alpha = self.alpha
        for i, sample in enumerate(source):
            previous_output = alpha * (previous_output + sample - previous_input)
            previous_input = sample
            source[i] = max(-32768, min(32767, round(previous_output)))
        self.previous_input, self.previous_output = previous_input, previous_output
        if sys.byteorder != 'little':
            source.byteswap()
        return source.tobytes()


class AcousticGateVAD:
    """Wrap an existing VAD with inexpensive, stateful, causal energy gating.

    ``set_active`` must be called before each frame by the segmenter.  This does
    not add buffering or a new start confirmation window.  The lower threshold
    during active speech is hysteresis, not a text-dependent acceptance rule.
    """
    def __init__(self, base_vad, config: AcousticGateConfig | None = None):
        """Initialize a causal energy gate around the supplied frame-level VAD."""
        self.base_vad = base_vad
        self.config = config or AcousticGateConfig()
        self._idle_levels = deque(maxlen=self.config.noise_window_frames)
        self._active = False
        self._speaker_levels = deque(maxlen=40)
        self._faint_voiced = deque(maxlen=self.config.relative_confirm_frames + 2)
        self._residual_levels = (deque(maxlen=self.config.relative_confirm_frames + 2)
                                 if self.config.relative_residual_onset else None)
        self._background_reference = None
        self._background_quiet = 0
        self._active_frames = 0
        self._long_turn_frames = ((self.config.relative_long_turn_ms + 19) // 20
            if self.config.relative_drop_db is not None and self.config.relative_long_turn_ms is not None else None)
        self._highpass = (_HighPass(self.config.sidechain_highpass_hz)
                          if self.config.sidechain_highpass_hz is not None else None)
        self.speaker_rms_dbfs = None
        self.noise_dbfs = self.config.initial_noise_dbfs
        self.last_frame = {}
        self.stats = {'frames': 0, 'raw_speech_frames': 0,
                      'accepted_speech_frames': 0, 'gated_speech_frames': 0}

    def set_active(self, active: bool):
        """Notify the gate when the streaming session enters or leaves an active speech segment."""
        if self._active and not active:
            self._speaker_levels.clear()
            self._faint_voiced.clear()
            self.speaker_rms_dbfs = None
        if active and not self._active and self._residual_levels is not None:
            self._residual_levels.clear()
            self._background_reference = None
            self._background_quiet = 0
        if self._long_turn_frames is not None:
            self._active_frames = self._active_frames + 1 if active else 0
        self._active = bool(active)
        if hasattr(self.base_vad, 'set_active'):
            self.base_vad.set_active(self._active)

    def _residual_onset_threshold(self, level, audible_floor, threshold):
        """Protect idle onset against audible residuals from the preceding relative endpoint."""
        levels = sorted(self._residual_levels)
        if not levels:
            self._background_reference = None
            return None
        residual = levels[len(levels) // 2]
        if level < max(audible_floor, residual - 8):
            self._background_quiet += 1
            if self._background_quiet >= 3:
                self._background_reference = None
                self._residual_levels.clear()
                return None
        else:
            self._background_quiet = 0
        return max(threshold, residual + 6)

    def _relative_threshold(self, raw, level, threshold):
        """Distinguish a sustained, audible level drop from WebRTC hangover on silence."""
        speaker = self.speaker_rms_dbfs
        drop = self.config.relative_drop_db
        confirm = self.config.relative_confirm_frames
        if self._long_turn_frames is not None and self._active_frames >= self._long_turn_frames:
            confirm = min(confirm, 8)
        if not confirm:
            return max(threshold, speaker - drop) if self._active and speaker is not None else threshold
        audible_floor = max(self.config.absolute_floor_dbfs, self.noise_dbfs + self.config.onset_snr_db)
        if self._background_reference is not None:
            near = self._background_reference - drop
            if not self._active and self._residual_levels is not None:
                return self._residual_onset_threshold(level, audible_floor, threshold)
            if not self._active and self.config.relative_idle_margin_db:
                # Carry the observed background across the final. The existing
                # two-of-three onset vote still applies to a louder return.
                if raw and level >= audible_floor:
                    self._background_quiet = 0
                else:
                    self._background_quiet += 1
                    if self._background_quiet >= 30:
                        self._background_reference = None
                        return None
                return max(threshold, near + self.config.relative_idle_margin_db)
            if raw and audible_floor <= level < near:
                self._background_quiet = 0
                if self._residual_levels is not None:
                    self._residual_levels.append(level)
            elif raw and level >= max(near, audible_floor):
                self._background_reference = None
                self._faint_voiced.clear()
                if self._residual_levels is not None:
                    self._residual_levels.clear()
            else:
                self._background_quiet += 1
                if self._background_quiet >= 20:
                    self._background_reference = None
                    if self._residual_levels is not None:
                        self._residual_levels.clear()
                        self._faint_voiced.clear()
            if self._background_reference is not None:
                return max(threshold, near)
        if self._active and speaker is not None:
            faint = raw and audible_floor <= level < speaker - drop
            self._faint_voiced.append(faint)
            if self._residual_levels is not None:
                self._residual_levels.append(level if faint else None)
            if sum(islice(reversed(self._faint_voiced), confirm + 2)) >= confirm:
                self._background_reference = speaker
                self._background_quiet = 0
                if self._residual_levels is not None:
                    measured = [value for value in self._residual_levels if value is not None]
                    self._residual_levels.clear()
                    self._residual_levels.extend(measured)
                return max(threshold, speaker - drop)
        return None

    def is_speech(self, frame: bytes, sample_rate: int) -> bool:
        """Combine the base VAD vote with calibrated energy and onset or continuation rules."""
        sidechain = self._highpass.step(frame, sample_rate) if self._highpass else frame
        raw = bool(self.base_vad.is_speech(sidechain, sample_rate))
        level = rms_dbfs(sidechain)
        # Use only past idle frames for this decision.  Starting immediately on
        # speech remains possible; no fixed calibration pause is imposed.
        margin = (self.config.continuation_snr_db if self._active
                  else self.config.onset_snr_db)
        threshold = max(self.config.absolute_floor_dbfs, self.noise_dbfs + margin)
        calibrated = len(self._idle_levels) >= self.config.minimum_noise_frames
        relative = self.config.relative_drop_db is not None
        speaker = self.speaker_rms_dbfs
        relative_threshold = self._relative_threshold(raw, level, threshold) if relative else None
        if relative_threshold is not None:
            threshold = relative_threshold
        bypass = relative_threshold is None and (
            (not calibrated and self.config.passthrough_before_calibration)
            or (self._active and self.config.continuation_uses_raw_vad))
        accepted = raw and (level >= threshold or bypass)
        # A high quantile across at least 120 ms rejects isolated peaks. Once a
        # reference exists, rejected quiet frames cannot pull it down.
        if relative and self._active and accepted and level >= threshold and (
                speaker is None or level >= speaker - self.config.relative_drop_db):
            self._speaker_levels.append(level)
            if len(self._speaker_levels) >= 6:
                levels = sorted(self._speaker_levels)
                self.speaker_rms_dbfs = levels[int(.75 * (len(levels) - 1))]
        self.last_frame = {'rms_dbfs': level, 'noise_dbfs': self.noise_dbfs,
                           'threshold_dbfs': threshold, 'raw_speech': raw,
                           'speech': accepted, 'active': self._active,
                           'noise_calibrated': calibrated, 'speaker_rms_dbfs': speaker,
                           'relative_background': self._background_reference is not None}
        self.stats['frames'] += 1
        self.stats['raw_speech_frames'] += int(raw)
        self.stats['accepted_speech_frames'] += int(accepted)
        self.stats['gated_speech_frames'] += int(raw and not accepted)
        if not self._active:
            self._idle_levels.append(level)
            ordered = sorted(self._idle_levels)
            index = int((len(ordered) - 1) * self.config.noise_quantile)
            observed = ordered[index]
            if len(ordered) >= self.config.minimum_noise_frames:
                self.noise_dbfs = observed
            else:
                # A quiet start can lower the prior immediately.  A speech or
                # noise onset cannot raise it before sufficient idle history.
                self.noise_dbfs = min(self.noise_dbfs, observed)
        return accepted

    @property
    def description(self):
        """Return the effective gate settings for session metadata."""
        return {'kind': 'adaptive_rms_gate', 'config': asdict(self.config),
                'base_vad': getattr(self.base_vad, 'description', {'kind': 'webrtcvad', 'mode': 2}),
                'noise_dbfs': self.noise_dbfs, 'stats': dict(self.stats)}
