"""CPU streaming stop/停 detector with the trained Zipformer feature and cache layout."""
import numpy as np
from ..config import ACOUSTIC_STOP_RESOURCE
from ..resources import ModelStore

FRAME_BYTES = 640
SAMPLE_RATE = 16000
INPUT_FRAMES = 29
SHIFT = 16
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
        features, *states = self._engine.get_inputs()
        if features.name != "features" or features.shape != [1, INPUT_FRAMES, 80]:
            raise ValueError("Unexpected Zipformer acoustic stop feature layout")
        self._state_names = [state.name for state in states]
        dtypes = {"tensor(float)": np.float32, "tensor(int32)": np.int32, "tensor(int64)": np.int64}
        self._seed = tuple(np.zeros(state.shape, dtypes[state.type]) for state in states)
        self._block(np.zeros(features.shape, np.float32), self._seed)

    def stream(self):
        """Reset acoustic state for a new 16 kHz PCM stream."""
        return ZipformerStopStream(self)

    def _block(self, features, state):
        inputs = dict(zip(self._state_names, state))
        logits, *state = self._engine.run(None, {"features": features, **inputs})
        scores = np.exp(logits[0] - logits.max())
        return scores / scores.sum(), state


class ZipformerStopStream:
    """Accept 20 ms PCM packets and fire on the first score crossing."""

    def __init__(self, model):
        self._model = model
        self._state = model._seed
        opts = model._fbank.FbankOptions()
        opts.frame_opts.dither = 0.0
        opts.frame_opts.snip_edges = False
        opts.mel_opts.num_bins = 80
        opts.mel_opts.low_freq = 20.0
        opts.mel_opts.high_freq = -400.0
        self._bank = model._fbank.OnlineFbank(opts)
        self._frame = 0
        self._active = False

    def step(self, frame):
        if len(frame) != FRAME_BYTES:
            raise ValueError("Zipformer acoustic stop expects 20 ms of mono 16 kHz PCM16")
        samples = np.frombuffer(frame, dtype="<i2").astype(np.float32) / 32768
        self._bank.accept_waveform(SAMPLE_RATE, samples.tolist())
        if self._bank.num_frames_ready < self._frame + INPUT_FRAMES:
            return None
        features = np.stack([self._bank.get_frame(i) for i in range(self._frame, self._frame + INPUT_FRAMES)])[None]
        self._frame += SHIFT
        self._bank.pop(SHIFT)
        scores, self._state = self._model._block(features, self._state)
        winner = next((i for i, threshold in enumerate(THRESHOLDS) if float(scores[i + 1]) >= threshold), None)
        first = winner is not None and not self._active
        self._active = winner is not None
        if first:
            return {"label": LABELS[winner], "score": float(scores[winner + 1]),
                    "threshold": THRESHOLDS[winner], "model": self._model.model_id}
