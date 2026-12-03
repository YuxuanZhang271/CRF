"""Acoustic evidence for the short Cantonese water-command pronunciation."""
import json
import sys

import numpy as np
from asr_windows_native import NativePrior as BASE_PRIOR

STATE = {}


def pronunciation_bias(tokenizer, trace):
    ids = {token: tokenizer.encode(token, add_special_tokens=False)[0] for token in ("擠", "挤", "水", "啲")}
    return {"phonetic_shape": ids, "capture": trace}


def voiced_bounds(raw):
    block = 320
    energies = np.sqrt(np.mean(raw[:len(raw) // block * block].reshape(-1, block) ** 2, axis=1))
    if not len(energies):
        return 0, len(raw)
    relevant = np.flatnonzero(energies > max(.001, .12 * np.max(energies)))
    if not len(relevant):
        return 0, len(raw)
    return max(0, (relevant[0] - 2) * block), min(len(raw), (relevant[-1] + 3) * block)


def unit(x):
    return x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-8)


def distance(left, right):
    cost = np.maximum(0, 1 - left @ right.T)
    n, m = cost.shape
    best = np.full((n + 1, m + 1), np.inf, dtype=np.float32)
    best[0, 0] = 0
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            best[i, j] = cost[i - 1, j - 1] + min(
                best[i - 1, j - 1], best[i - 1, j] + .10, best[i, j - 1] + .10)
    return float(best[-1, -1]) / max(n, m)


def load_prototypes(path):
    with np.load(path, allow_pickle=False) as file:
        return {key: unit(file[key].astype(np.float32)) for key in file.files}


def diagnose(embeddings, wav, prototypes):
    start, end = voiced_bounds(wav)
    scale = len(embeddings) / len(wav)
    start, end = round(start * scale), round(end * scale)
    span = embeddings[start:max(start + 1, end)]
    if not 5 <= len(span) <= 11:
        return None
    x = unit(span.astype(np.float32))
    labels = {}
    for key, y in prototypes.items():
        if not .61 <= len(y) / len(x) <= 1.60:
            continue
        positive = key.startswith(('p_water_00_', 'train_squeeze_00_'))
        water_particle = key.startswith(('p_water_01_', 'train_squeeze_01_'))
        group = 'positive' if positive else 'particle' if water_particle else 'alternative'
        labels.setdefault(group, []).append((distance(x, y), key))
    if set(labels) != {'positive', 'particle', 'alternative'}:
        return None
    positive = min(labels['positive'])
    alternative = min(labels['alternative'])
    particle = min(labels['particle'])
    return {'positive': positive, 'alternative': alternative, 'particle': particle, 'frames': len(span),
            'clear': (positive[0] <= .32 and alternative[0] - positive[0] >= .005
                      and particle[0] - positive[0] >= .055)}


class ShortPronunciationPrior:
    def __init__(self, spec):
        self.ids = spec.get('phonetic_shape')
        self.trace = spec.get('capture')
        self.base = None if self.ids else BASE_PRIOR(spec)
        self.n = 0

    def __call__(self, input_ids, scores):
        if self.base is not None:
            return self.base(input_ids, scores)
        self.n += 1
        if ('encoded' not in STATE or self.n > 10
                or int(input_ids[0, -1]) not in (self.ids['擠'], self.ids['挤'])):
            return scores
        evidence = diagnose(STATE['encoded'].squeeze(0).float().cpu().numpy(), STATE['wav'], STATE['prototypes'])
        if evidence is not None:
            original = int(scores[0].argmax())
            water = self.ids['水']
            extra = self.ids['啲']
            delta = float(scores[0, extra] - scores[0, water])
            vote = evidence['clear'] and original == extra and 0 <= delta <= 5
            if vote:
                scores[0, water] += delta + .12
            print(json.dumps({'case': self.trace, 'acoustic': evidence, 'word_delta': delta,
                              'modified': vote}), file=sys.stderr, flush=True)
        return scores
