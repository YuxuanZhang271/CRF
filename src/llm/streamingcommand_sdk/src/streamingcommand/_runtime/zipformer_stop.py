"""CPU streaming stop/停 detector with the trained Zipformer feature and cache layout."""
import numpy as np
from ..config import ACOUSTIC_STOP_RESOURCE
from ..resources import ModelStore
from .stop_frontend import FRAME_BYTES, FRONTENDS, INPUT_FRAMES, SAMPLE_RATE, SHIFT, StopFrontend

LABELS = ("stop", "停")
THRESHOLDS = (0.35, 0.95)
MODEL_ID = "zipformer-start-tail-recovery"


class ZipformerStop:
    """Load one CPU ONNX session and use it across independent audio streams."""

    def __init__(self, config):
        try:
            import kaldi_native_fbank
        except ImportError as exc:
            raise RuntimeError(
                "Zipformer acoustic stop requires the streamingcommand[zipformer-stop] extra"
            ) from exc
        import onnxruntime as ort

        self._fbank = kaldi_native_fbank
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        store = ModelStore.from_config(config)
        model = store.ensure(ACOUSTIC_STOP_RESOURCE) / "zipformer-start-tail.onnx"
        self.model_id = store.source(ACOUSTIC_STOP_RESOURCE).get("variant", MODEL_ID)
        self._engine = ort.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])
        metadata = self._engine.get_modelmeta().custom_metadata_map
        self.frontend = metadata.get("stop.frontend", "raw")
        output = metadata.get("stop.output", "softmax")
        if self.frontend not in FRONTENDS or output not in ("softmax", "sigmoid"):
            raise ValueError("Unknown Zipformer acoustic stop frontend or score format")
        self.independent = output == "sigmoid"
        if self.independent and "stop.thresholds" not in metadata:
            raise ValueError("Independent acoustic stop scores require two calibrated thresholds")
        thresholds = metadata.get("stop.thresholds")
        self.thresholds = tuple(map(float, thresholds.split(","))) if thresholds else THRESHOLDS
        self.cooldown_ms = config.command.acoustic_stop_same_keyword_cooldown_ms
        features, *states = self._engine.get_inputs()
        if features.name != "features" or features.shape != [1, INPUT_FRAMES, 80]:
            raise ValueError("Unexpected Zipformer acoustic stop feature layout")
        self._state_names = [state.name for state in states]
        dtypes = {"tensor(float)": np.float32, "tensor(int32)": np.int32, "tensor(int64)": np.int64}
        self._seed = tuple(np.zeros(state.shape, dtypes[state.type]) for state in states)
        self.decision()
        self._block(np.zeros(features.shape, np.float32), self._seed)

    def decision(self, *, thresholds=None, cooldown_ms=None):
        return StopDecision(self.thresholds if thresholds is None else thresholds, independent=self.independent,
                            cooldown_ms=self.cooldown_ms if cooldown_ms is None else cooldown_ms)

    def stream(self, *, thresholds=None, cooldown_ms=None):
        """Reset acoustic state for a new 16 kHz PCM stream."""
        return ZipformerStopStream(self, self.decision(thresholds=thresholds, cooldown_ms=cooldown_ms))

    def _block(self, features, state):
        inputs = dict(zip(self._state_names, state))
        logits, *state = self._engine.run(None, {"features": features, **inputs})
        if self.independent:
            if logits.shape != (1, 2):
                raise ValueError("Expected two independent acoustic stop logits")
            return 1 / (1 + np.exp(-np.clip(logits[0], -80, 80))), state
        scores = np.exp(logits[0] - logits.max())
        return scores / scores.sum(), state


class StopDecision:
    """Fire on the current crossing and optionally suppress later same-word edges."""

    def __init__(self, thresholds, *, independent, cooldown_ms):
        if len(thresholds) != 2 or not all(0. < value < 1. for value in thresholds):
            raise ValueError("Expected two acoustic stop thresholds between zero and one")
        if type(cooldown_ms) is not int or cooldown_ms < 0:
            raise ValueError("Expected nonnegative acoustic stop cooldown in milliseconds")
        self.thresholds = thresholds
        self.independent = independent
        self.cooldown_ms = cooldown_ms
        self.reset()

    def reset(self):
        self.active = (False, False)
        self.last = [-float("inf"), -float("inf")]

    def step(self, scores, at_ms):
        hits = tuple(float(score) >= threshold for score, threshold in zip(scores, self.thresholds))
        previous, self.active = self.active, hits
        if self.independent:
            eligible = [i for i, hit in enumerate(hits) if hit and not previous[i]
                        and at_ms - self.last[i] >= self.cooldown_ms]
            if not eligible:
                return None
            winner = max(eligible, key=lambda i: (float(scores[i]) - self.thresholds[i]) / (1. - self.thresholds[i]))
        else:
            if not any(hits) or any(previous):
                return None
            winner = hits.index(True)
            if at_ms - self.last[winner] < self.cooldown_ms:
                return None
        self.last[winner] = at_ms
        return winner


class ZipformerStopStream:
    """Accept 20 ms PCM packets and fire on the first score crossing."""

    def __init__(self, model, decision):
        self._model = model
        self._decision = decision
        self._state = model._seed
        self._frontend = StopFrontend(model.frontend, fbank=model._fbank)
        self._bank = self._frontend.bank
        self.audio_ms = 0
        self.last_scores = None

    def reset_decision(self):
        """Rearm keyword crossings while retaining all acoustic context."""
        self._decision.reset()

    def step(self, frame):
        features = self._frontend.step(frame)
        self.audio_ms += 20
        self.last_scores = None
        if features is None:
            return None
        scores, self._state = self._model._block(features, self._state)
        self.last_scores = scores if self._model.independent else scores[1:]
        winner = self._decision.step(self.last_scores, self.audio_ms)
        if winner is not None:
            return {"label": LABELS[winner], "score": float(self.last_scores[winner]),
                    "threshold": self._decision.thresholds[winner], "model": self._model.model_id}
