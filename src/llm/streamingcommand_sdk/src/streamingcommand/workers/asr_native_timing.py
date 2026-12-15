"""Synchronized stage measurements for opt-in native ASR diagnostics."""
from contextlib import ExitStack
from time import perf_counter

import torch


class FrontendTimer:
    def __init__(self, frontend, timer):
        self.frontend = frontend
        self.timer = timer

    def __getattr__(self, name):
        return getattr(self.frontend, name)

    def __call__(self, *args, **kwargs):
        return self.timer.measure('audio_frontend_ms', self.frontend, *args, **kwargs)


class NativeStageTiming:
    def __init__(self, model, processor):
        self.model = model
        self.processor = processor
        self.stages = {}
        self.active = {}

    def clock(self):
        if self.model.device.type == 'cuda':
            torch.cuda.synchronize(self.model.device)
        return perf_counter()

    def measure(self, key, call, *args, **kwargs):
        start = self.clock()
        result = call(*args, **kwargs)
        self.stages[key] = (self.clock() - start) * 1000
        return result

    def _observe(self, module, key):
        def before(*_):
            if key not in self.stages and (key == 'prefill_ms' or 'prefill_ms' in self.active):
                self.active[key] = self.clock()

        def after(*_):
            started = self.active.pop(key, None)
            if started is not None:
                self.stages[key] = (self.clock() - started) * 1000

        self.hooks.callback(module.register_forward_pre_hook(before).remove)
        self.hooks.callback(module.register_forward_hook(after).remove)

    def __enter__(self):
        self.hooks = ExitStack()
        extractor = self.processor.feature_extractor
        self.processor.feature_extractor = FrontendTimer(extractor, self)
        self.hooks.callback(setattr, self.processor, 'feature_extractor', extractor)
        thinker = self.model.thinker
        self._observe(thinker, 'prefill_ms')
        self._observe(thinker.audio_tower, 'audio_tower_ms')
        self._observe(thinker.lm_head, 'prefill_lm_head_ms')
        return self

    def __exit__(self, *args):
        self.hooks.close()

    def result(self):
        prefill = self.stages.get('prefill_ms', 0.)
        audio = self.stages.get('audio_tower_ms', 0.)
        projection = self.stages.get('prefill_lm_head_ms', 0.)
        return {**self.stages, 'audio_tower_ms': audio, 'prefill_lm_head_ms': projection,
                'prefill_body_ms': max(0., prefill - audio - projection),
                'decode_loop_ms': max(0., self.stages['generate_ms'] - prefill)}
