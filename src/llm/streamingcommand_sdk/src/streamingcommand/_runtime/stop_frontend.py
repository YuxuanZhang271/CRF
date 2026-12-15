"""One causal 20 ms PCM frontend for Zipformer training, evaluation and inference."""
from collections import deque
import math

import numpy as np


SAMPLE_RATE = 16000
FRAME_BYTES = 640
INPUT_FRAMES = 29
SHIFT = 16
FRONTENDS = ("raw", "cmvn", "agc", "slow-agc")
_GAIN_RAMP = np.arange(1, 321, dtype=np.float32) / 320


class _AGC:
    def __init__(self):
        self.noise = .0006
        self.gain = 1.

    def __call__(self, samples):
        rms = math.sqrt(float(samples @ samples) / len(samples))
        peak = float(np.max(np.abs(samples)))
        if rms < max(.004, 2 * self.noise):
            self.noise += .025 * (rms - self.noise)
        # A soft gate preserves the noise floor and the quiet leading edge.
        floor = max(.002, min(.008, 2.8 * self.noise))
        gate = min(1., max(0., (rms - floor) / floor))
        wanted = 1. + gate * (min(8., max(1., .05 / max(rms, floor))) - 1.)
        ceiling = .98 / max(peak, .001)
        first = min(self.gain, ceiling)
        smoothing = .64 if wanted > first else .83
        self.gain = min(ceiling, first + smoothing * (wanted - first))
        return samples * (first + (self.gain - first) * _GAIN_RAMP)


class _SlowAGC:
    """Boost sustained weak speech and hold gain through brief closures."""

    def __init__(self):
        self.power = 0.
        self.gain = 1.
        self.weak_packets = 0
        self.quiet_packets = 0
        self.near_hold = 0

    def __call__(self, samples):
        power = float(samples @ samples) / len(samples)
        peak = float(np.max(np.abs(samples)))
        self.near_hold = max(0, self.near_hold - 1)
        if power >= .0562**2 or peak >= .35:
            self.near_hold = 40
        if self.near_hold:
            self.power = 0.
            self.weak_packets = self.quiet_packets = 0
            wanted = 1.
        elif power >= .0024**2:
            self.weak_packets += 1
            self.quiet_packets = 0
            self.power = power if self.power == 0. else self.power + .0392 * (power - self.power)
            wanted = min(4., max(1., .0316 / math.sqrt(self.power))) if self.weak_packets >= 12 else 1.
        else:
            self.quiet_packets += 1
            wanted = self.gain if self.quiet_packets <= 12 else 1.
            if self.quiet_packets > 30:
                self.weak_packets = 0
                self.power = 0.

        # Near speech at unity is left untouched. A peak can limit an active
        # boost immediately without requiring any future samples.
        ceiling = max(1., .98 / max(peak, .001))
        first = min(self.gain, ceiling)
        self.gain = min(ceiling, first + .0392 * (wanted - first))
        return samples if first == self.gain == 1. else samples * (first + (self.gain - first) * _GAIN_RAMP)


class _CMVN:
    def __init__(self):
        self.mean = np.full(80, -9., dtype=np.float32)
        self.variance = np.full(80, 9., dtype=np.float32)

    def __call__(self, frame):
        # Estimate moments only from speech-like frames. Apply a bounded blend
        # toward a stable log-mel scale so silence stays at its measured level.
        activity = min(1., max(0., (float(frame.max()) + 10.) / 4.))
        delta = frame - self.mean
        scale = np.minimum(1.75, 3. / np.sqrt(np.maximum(3., self.variance)))
        adjusted = np.clip(delta * scale - 9. - frame, -5., 5.)
        weight = .025 * activity
        self.mean += weight * delta
        self.variance += weight * ((1. - weight) * delta**2 - self.variance)
        return frame + .65 * activity * adjusted


class StopFrontend:
    def __init__(self, mode="raw", *, fbank=None):
        if mode not in FRONTENDS:
            raise ValueError(f"Unknown acoustic stop frontend: {mode}")
        if fbank is None:
            import kaldi_native_fbank as fbank
        options = fbank.FbankOptions()
        options.frame_opts.dither = 0.
        options.frame_opts.snip_edges = False
        options.mel_opts.num_bins = 80
        options.mel_opts.low_freq = 20.
        options.mel_opts.high_freq = -400.
        self.bank = fbank.OnlineFbank(options)
        self.offset = 0
        normalizer = {"agc": _AGC, "slow-agc": _SlowAGC}.get(mode)
        self.agc = normalizer() if normalizer is not None else None
        self.cmvn = _CMVN() if mode == "cmvn" else None
        self.frames = deque()
        self.next_frame = 0

    def step(self, packet):
        if len(packet) != FRAME_BYTES:
            raise ValueError("Zipformer acoustic stop expects 20 ms of mono 16 kHz PCM16")
        samples = np.frombuffer(packet, dtype="<i2").astype(np.float32) / 32768
        if self.agc is not None:
            samples = self.agc(samples)
        self.bank.accept_waveform(SAMPLE_RATE, samples.tolist())
        available = self.bank.num_frames_ready
        if self.cmvn is not None:
            for index in range(self.next_frame, available):
                self.frames.append(self.cmvn(self.bank.get_frame(index)))
            self.next_frame = available
        if available < self.offset + INPUT_FRAMES:
            return None
        if self.cmvn is None:
            features = [self.bank.get_frame(i) for i in range(self.offset, self.offset + INPUT_FRAMES)]
        else:
            features = list(self.frames)[:INPUT_FRAMES]
            for _ in range(SHIFT):
                self.frames.popleft()
        block = np.stack(features)[None]
        self.offset += SHIFT
        self.bank.pop(SHIFT)
        return block


def feature_blocks(pcm, mode):
    """Use the live packet path on a recording and return its block times and features."""
    frontend = StopFrontend(mode)
    for offset in range(0, len(pcm) - FRAME_BYTES + 1, FRAME_BYTES):
        block = frontend.step(pcm[offset:offset + FRAME_BYTES])
        if block is not None:
            yield offset // 32 + 20, block
