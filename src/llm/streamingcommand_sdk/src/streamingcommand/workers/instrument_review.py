"""V25 English instrument review for the native worker, using the original audio encoder result."""
import hashlib
import os
from pathlib import Path
import re


TARGETS = {
    "give": ("forceps", "gauze", "needle holder", "surgical clip", "clip", "curved grasper",
             "straight grasper", "grasper", "laparoscopic scissors", "Mayo scissors", "scissors",
             "cotton swab", "syringe", "retractor", "scalpel", "suction tube", "specimen bag", "suture"),
    "reset": ("endoscope", "scrub nurse"),
}
VALID = {a: {t.lower() for t in names} for a, names in TARGETS.items()}
VALID["give"].update({"scissor", "mayo scissor", "laparoscopic scissor", "forcep", "clips",
                      "surgical clips", "sutures", "needle holders", "gauzes", "graspers"})
BLOCK = set("no not never stop cancel please it me us him her you them this that my your and or "
            "a an the go now more less all up down left right to off on out for in".split())
CONTEXT = {"give": "Surgical commands. Give: " + ", ".join(TARGETS["give"]) + ".",
           "reset": "Reset endoscope. Reset scrub nurse.",
           "needle_holder": "Surgical instrument: needle holder."}
WEIGHTS = {"give": 1.0, "reset": 7.25, "needle_holder": 6.0, "scrub_nurse": 10.5}
SHORT_LIMIT = 3 * 16000
SCRUB_LIMIT = 5 * 16000
NURSE_LIMIT = 12 * 16000
MIN_SIBILANT_MS = 120


def parts(text):
    match = re.fullmatch(r"(give|reset) ([a-z]+(?: [a-z]+)?)[.]?", text.strip().lower())
    return match.groups() if match else ("", "")


def fused_reset_target(target):
    # Only split a fused object into multiple words. Never change one device into another.
    if " " in target or len(target) < 8:
        return None
    stem = target.removesuffix("e")
    for name in TARGETS["reset"]:
        if " " in name and stem.startswith(name[:2]) and stem.endswith(name.removesuffix("e")[-2:]):
            return name
    return None


# Match only the object span. The leading words are never proposed or rewritten.
HOLDER = re.compile(r"((?:[a-z]+ ){0,3})(?:little|middle) (holders?\.?)", re.ASCII | re.I)
HOLDER_BLOCK = {"no", "not", "never", "stop", "cancel", "reset", "without", "and", "or"}
# Only the observed object phrases. Never match scalpel(s) alone.
SCRUB = re.compile(r"((?:(?:reset|we set) )?(?:the )?)(?:scalpelers|squablers|scrubblers|scalpel nurse)(\.?)",
                   re.ASCII | re.I)


def holder_candidate(text):
    match = HOLDER.fullmatch(text.strip())
    if not match:
        return None
    prefix, suffix = match.groups()
    if HOLDER_BLOCK.intersection(prefix.lower().split()):
        return None
    return prefix, suffix


def final_sibilant_ms(waveform):
    """Measure sustained frication after the last strong voiced frame, mono 16 kHz."""
    # Stagger the windows by 10 ms so that a weak frame boundary need not split /s/.
    return max(_sibilant_run_ms(waveform), _sibilant_run_ms(waveform[160:]))


def _sibilant_run_ms(waveform):
    import numpy as np

    # 20 ms frames. Find the last low-frequency frame within 16 dB of peak.
    frames = np.asarray(waveform, dtype=np.float32)
    frames = frames[:len(frames) // 320 * 320].reshape(-1, 320)
    if not len(frames):
        return 0
    power = (frames * frames).mean(axis=1)
    peak = power.max()
    spectrum = abs(np.fft.rfft(frames * np.hanning(320))) ** 2
    high = spectrum[:, 60:].sum(axis=1)  # 3 kHz and above
    total = spectrum.sum(axis=1)
    voiced = np.flatnonzero((power > peak * 0.025) & (high < 0.16 * total))
    if not len(voiced):
        return 0
    # In the next 320 ms, ignore quiet frames below peak -32 dB.
    tail = slice(voiced[-1] + 1, voiced[-1] + 17)
    hiss = (power[tail] > peak * 0.00063) & (high[tail] > 0.32 * total[tail])
    run = longest = 0
    for active in hiss:
        run = run + 1 if active else 0
        longest = max(longest, run)
    return longest * 20


def route(text, language, samples):
    if language != "English" or not 6400 <= samples <= NURSE_LIMIT:
        return None
    action, target = parts(text)
    if SCRUB.fullmatch(text.strip()):
        # Automatic language detection can produce a longer window. Require the
        # explicit noun "nurse" in that case, never a bare instrument name.
        if samples > SCRUB_LIMIT and not text.strip().rstrip(".").lower().endswith(" nurse"):
            return None
        # Preserve the qualified short "Reset scalpelers" decoder and its prompt.
        if samples <= SHORT_LIMIT and action == "reset" and fused_reset_target(target):
            return "reset"
        return "scrub_nurse"
    if samples > SHORT_LIMIT:
        return None
    if not action:
        return "needle_holder" if holder_candidate(text) is not None else None
    if any(target in names for names in VALID.values()) or set(target.split()) & BLOCK:
        return None
    if target == "back" or target.startswith("back "):
        return None
    if action == "reset" and not fused_reset_target(target):
        return None
    return action


def accept(action, text, original):
    if action == "scrub_nurse":
        match = SCRUB.fullmatch(original.strip())
        if not match:
            return False
        prefix, end = match.groups()
        return text.strip() in (prefix + "scrub nurse" + end, prefix + "Scrub nurse" + end)
    if action == "needle_holder":
        span = holder_candidate(original)
        if span is None:
            return False
        prefix, suffix = span
        return text.strip() in (prefix + "needle " + suffix, prefix + "Needle " + suffix)
    verb, target = parts(text)
    if action == "reset" and target != fused_reset_target(parts(original)[1]):
        return False
    return verb == action and target in VALID[action]


class PhrasePrior:
    """Bias only object tokens after an exact prefix, respecting text boundaries."""

    def __init__(self, tokenizer, action, boundaries, original=None):
        self.weight = WEIGHTS[action]
        self.boundaries = set(boundaries)
        self.start = None
        self.steps = {}
        self.changes = []
        if action in ("needle_holder", "scrub_nurse"):
            if action == "needle_holder":
                prefix, _ = holder_candidate(original)
                word = "needle"
            else:
                prefix = SCRUB.fullmatch(original.strip()).group(1)
                word = "scrub nurse" if prefix else "Scrub nurse"
            ids = tokenizer.encode(prefix.rstrip(), add_special_tokens=False)
            target = tokenizer.encode(prefix + word, add_special_tokens=False)
            if target[:len(ids)] == ids:
                for i in range(len(ids), len(target)):
                    self.steps[tuple(target[:i])] = {target[i]}
            return
        for form in (action.title(), action):
            prefix = tokenizer.encode(form, add_special_tokens=False)
            for target in TARGETS[action]:
                ids = tokenizer.encode(form + " " + target, add_special_tokens=False)
                if ids[:len(prefix)] != prefix:
                    continue
                for i in range(len(prefix), len(ids)):
                    self.steps.setdefault(tuple(ids[:i]), set()).add(ids[i])

    def __call__(self, input_ids, scores):
        if self.start is None:
            self.start = input_ids.shape[1]
        options = self.steps.get(tuple(input_ids[0, self.start:].tolist()))
        if not options:
            return scores
        winner = int(scores[0].argmax())
        if winner in self.boundaries:
            return scores
        updated = scores.clone()
        updated[0, list(options)] += self.weight
        new = int(updated[0].argmax())
        if winner != new:
            self.changes.append(dict(before=winner, after=new, gap=float(scores[0, winner]-scores[0, new])))
        return updated


def review_context(action, context):
    if action != "scrub_nurse":
        return CONTEXT[action]
    # Keep the original action vocabulary and the competing instrument. Add
    # the reset targets only to this second decode, never to the global prompt.
    anchor = "harmonic scalpel,"
    if anchor in context:
        return context.replace(anchor, anchor + " endoscope, scrub nurse,", 1)
    return context + " endoscope, scrub nurse."


OUTPUT_WEIGHTS = "asr-scrub-output.safetensors"


def install_output_rows(asr, path, checksum):
    """Apply only the fitted output rows, leaving tied input embeddings unchanged."""
    import torch
    from safetensors.torch import load

    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != checksum:
        raise ValueError("V25 output adapter checksum mismatch")
    weights = load(payload)
    head = asr.model.hf_model.thinker.lm_head
    ids, delta = weights["token_ids"], weights["delta"]
    if (ids.dtype != torch.long or ids.ndim != 1 or len(ids) != 4 or
            not torch.all(ids[1:] > ids[:-1]) or ids[0] < 0 or ids[-1] >= head.out_features or
            delta.shape != (len(ids), head.in_features) or not torch.isfinite(delta).all()):
        raise ValueError("Invalid V25 output adapter")
    ids = ids.to(head.weight.device)
    delta = delta.to(head.weight)

    def update(module, inputs, logits):
        # The same linear map is used during prefill and captured CUDA decoding.
        logits.index_add_(-1, ids, torch.nn.functional.linear(inputs[0], delta))

    return head.register_forward_hook(update)


def configure(asr, weights, checksum):
    """Select the wrapper only on a freshly constructed native V25 backend."""
    if asr.worker.name != "yue_recognition_worker.py" or not asr.worker_environment.get("STREAMINGCOMMAND_ASR_COMPACT_LORA"):
        raise ValueError("Instrument review requires the native V25 worker")
    asr.worker_environment.update(PHONO_OUTPUT_WEIGHTS=str(weights), PHONO_OUTPUT_SHA256=checksum)
    asr.worker = Path(__file__).resolve()
    asr.status.update(worker=str(asr.worker), instrument_review=True, scrub_nurse_review=True,
                      output_adapter_sha256=checksum)


def install(asr, worker, boundaries):
    original = asr.transcribe
    native = worker.asr_windows_native.NativeWindowsASR.transcribe
    thinker = asr.model.hf_model.thinker
    get_features = thinker.get_audio_features
    state = worker.STATE

    def transcribe(audio, context="", language=None, **kwargs):
        samples = len(audio[0])
        if (language not in ("English", None) or state.get("incoming") or kwargs.get("previous_asr_text")
                or context.startswith("__PHONO_ACOUSTIC_PREFIX__") or not 6400 <= samples <= NURSE_LIMIT):
            return original(audio, context=context, language=language, **kwargs)

        # The SDK worker serializes requests. Retain one reference for this request only.
        features = []

        def remember(*args, **opts):
            result = get_features(*args, **opts)
            features.append(result)
            return result

        thinker.get_audio_features = remember
        try:
            first = original(audio, context=context, language=language, **kwargs)
        finally:
            thinker.get_audio_features = get_features
        text = first[0].text
        detected = language or first[0].language
        action = route(text, detected, samples)
        if language is None and action != "scrub_nurse":
            return first
        if action is None or "selection" in state or len(features) != 1:
            return first

        evidence = {}
        if action == "scrub_nurse":
            # "nurse" has a final /s/. A clear non-sibilant ending (scalpel)
            # must not receive the object prior, even for a fused spelling.
            duration = final_sibilant_ms(audio[0])
            if duration < MIN_SIBILANT_MS:
                return first
            evidence["final_sibilant_ms"] = duration

        previous = asr.sampling_params.logit_bias
        bias = PhrasePrior(asr.processor.tokenizer, action, boundaries, text)
        state.update(reusing=True, reuse_count=0, final=features[0])
        try:
            asr.sampling_params.logit_bias = bias
            second = native(asr, audio, context=review_context(action, context), language=detected, **kwargs)
            if state["reuse_count"] != 1:
                raise RuntimeError("Instrument review did not reuse one audio encoder result")
        finally:
            asr.sampling_params.logit_bias = previous
            for key in ("reusing", "reuse_count", "final"):
                state.pop(key, None)
        selected = int(accept(action, second[0].text, text))
        state["selection"] = (selected, {"final_arbitration": dict(
            selected_generation_index=selected, ran_alternative=True, encoder_count=1,
            encoder_reused=True, baseline_text=text, alternative_text=second[0].text,
            transcript_review=action, weight=bias.weight, changes=bias.changes, **evidence)})
        return second if selected else first

    asr.transcribe = transcribe


def main():
    import yue_recognition_worker as worker
    from asr_boundary_prior_guard import BOUNDARIES

    build_native = worker.portable_worker.build_engine

    def build_adapted(args):
        result = build_native(args)
        digest = os.environ["PHONO_OUTPUT_SHA256"]
        install_output_rows(result[0], Path(os.environ["PHONO_OUTPUT_WEIGHTS"]), digest)
        result[1].inventory["output_adapter_sha256"] = digest
        return result

    def prior(bias):
        return bias if isinstance(bias, PhrasePrior) else worker.short_word.ShortPronunciationPrior(bias)

    def engine(args):
        result = worker.build_engine(args)
        install(result[0], worker, BOUNDARIES)
        return result

    worker.asr_windows_native.NativePrior = prior
    worker.portable_worker.build_engine = build_adapted
    return worker.portable_worker.main(
        engine_builder=engine, context_bias=worker.fixed_bias, final_selection=worker.final_selection)


if __name__ == "__main__":
    raise SystemExit(main())
