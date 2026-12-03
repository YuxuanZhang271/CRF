"""CPU-only causal acoustic matching of English stop and Cantonese 停."""
from functools import lru_cache
from pathlib import Path

import numpy as np

from .paths import ASSETS

_FRAME_SAMPLES = 320
_HOP = 160
_WINDOW = np.hanning(400).astype(np.float32)
_FREQUENCIES = np.arange(257) * 16000 / 512
_EDGES = 700 * np.expm1(np.linspace(np.log1p(100 / 700), np.log1p(7600 / 700), 26))
_MEL = np.maximum(0, np.minimum(
    (_FREQUENCIES - _EDGES[:-2, None]) / np.diff(_EDGES)[:-1, None],
    (_EDGES[2:, None] - _FREQUENCIES) / np.diff(_EDGES)[1:, None]))
_MEL = (_MEL / _MEL.sum(axis=1, keepdims=True)).astype(np.float32)
_DCT = (np.sqrt(2 / 24) * np.cos(np.pi / 24 * np.arange(1, 9)[:, None] *
                                (np.arange(24) + .5)) / 20).astype(np.float32)
_LABELS = ("stop", "停")


@lru_cache(maxsize=1)
def _templates(asset):
    if not asset.is_file():
        raise FileNotFoundError("Configure command.acoustic_stop_templates or use the Zipformer backend")
    with np.load(asset, allow_pickle=False) as data:
        spectra, envelopes, lengths, limits = (data[key] for key in (
            'spectra', 'envelopes', 'lengths', 'limits'))
    mask = np.arange(spectra.shape[1]) >= spectra.shape[1] - lengths[:, None]
    return spectra, envelopes, lengths, limits, mask


class AcousticStop:
    """Match two reference pronunciations per language with a shared spectrum and timing."""
    def __init__(self, templates=None):
        asset = Path(templates).expanduser().resolve() if templates else ASSETS / 'acoustic_stop' / 'templates.npz'
        self.spectra, self.envelopes, self.lengths, self.limits, self.mask = _templates(asset)
        self.width = self.spectra.shape[1]
        self.spectral_history = np.zeros((self.width, 8), dtype=np.float32)
        self.level_history = np.full(self.width, -11.0, dtype=np.float32)
        self.window = np.zeros(len(_WINDOW), dtype=np.float32)
        self.matching = False
        self.frames_seen = 0

    def reset_decision(self):
        """Allow the next matching packet to fire with the current acoustic history."""
        self.matching = False

    def step(self, frame):
        samples = np.frombuffer(frame, dtype='<i2').astype(np.float32)
        # Advance the feature history in 10 ms steps and decide once per PCM packet.
        self.spectral_history[:-2] = self.spectral_history[2:]
        self.level_history[:-2] = self.level_history[2:]
        for i, hop in enumerate(samples.reshape(2, _HOP), start=-2):
            self.window[:-_HOP] = self.window[_HOP:]
            self.window[-_HOP:] = hop / 32768
            power = np.abs(np.fft.rfft(self.window * _WINDOW, 512)) ** 2
            mel = 10 * np.log10(np.maximum(_MEL @ power.astype(np.float32), 1.e-11))
            peak = mel.max()
            self.spectral_history[i] = _DCT @ np.maximum(mel, peak - 25)
            self.level_history[i] = peak / 10
        self.frames_seen += 2

        if float(samples @ samples) < _FRAME_SAMPLES * 32**2:
            self.matching = False
            return None
        spectral_error = self.spectral_history - self.spectra
        spectral_distance = np.einsum('ijk,ijk,ij->i', spectral_error, spectral_error,
                                       self.mask) / (self.lengths * 8)
        local_peak = np.max(np.where(self.mask, self.level_history, -np.inf), axis=1)
        envelope = np.maximum(self.level_history - local_peak[:, None], -4.0)
        level_error = envelope - self.envelopes
        envelope_distance = np.einsum('ij,ij,ij->i', level_error, level_error,
                                       self.mask) / self.lengths
        distance = spectral_distance + .05 * envelope_distance
        distance[self.lengths > self.frames_seen] = np.inf
        by_reference = distance.reshape(len(self.limits), -1)
        # Both references for a language must match at this packet boundary.
        # The largest normalized distance is the limiting reference.
        ratio = (by_reference.min(axis=1) / self.limits).reshape(len(_LABELS), 2).max(axis=1)
        winner = int(np.argmin(ratio))
        hit = ratio[winner] <= 1.0
        first_hit = hit and not self.matching
        self.matching = hit
        if first_hit:
            row = 2 * winner
            best_scale = int(by_reference[row].argmin())
            matched_frames = self.lengths.reshape(len(self.limits), -1)[row, best_scale]
            return _LABELS[winner], float(ratio[winner]), int(matched_frames) / 2
