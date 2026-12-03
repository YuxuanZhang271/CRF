import base64
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from streamingcommand._runtime.asr_backend import default_context
from streamingcommand.workers.asr_prompt_echo import prompt_echo, stop_on_prompt_echo


def test_short_ordered_prompt_copy_is_distinguished_from_short_commands():
    context = default_context()
    command_list = context.split(".")[1].split("start tracking")[0].lstrip()
    item_list = context.split(".")[0].replace(" stomach,", "")
    assert prompt_echo(command_list, context, 11520, "English")
    assert prompt_echo(item_list, context, 23360, "English")
    assert prompt_echo("Stop. Go backwards.", context, 11520, "English") is None
    assert prompt_echo(" ".join(reversed(item_list.split())), context, 11520, "English") is None
    assert prompt_echo(command_list, context, 140000, "English") is None
    assert prompt_echo(command_list, context, 11520, "Cantonese") is None


def test_early_stop_checks_only_suspicious_generation_lengths():
    import torch
    from transformers import StoppingCriteriaList

    class Tokenizer:
        def __init__(self):
            self.calls = []

        def decode(self, ids, **kwargs):
            self.calls.append(ids)
            return default_context().split(".")[0]

    tokenizer = Tokenizer()
    criterion = StoppingCriteriaList([stop_on_prompt_echo(tokenizer, 4, default_context(), 16000)])
    assert not criterion(torch.ones((1, 35), dtype=torch.long), None).item()
    assert not tokenizer.calls
    assert criterion(torch.ones((1, 36), dtype=torch.long), None).item()
    assert len(tokenizer.calls[0]) == 32


@pytest.mark.parametrize("enabled", [False, True])
def test_worker_preserves_raw_echo_but_only_publishes_real_stop(enabled):
    worker = Path(__file__).resolve().parents[1] / "src/streamingcommand/workers"
    script = """
from copy import copy
from types import SimpleNamespace
from portable_worker import main

class Sampling(SimpleNamespace):
    def clone(self):
        return copy(self)

def build(args):
    def generate(prompts, sampling_params, use_tqdm=False):
        output = SimpleNamespace(text=prompts[0], token_ids=[1, 2, 3])
        return [SimpleNamespace(outputs=[output])]

    def transcribe(audio, context, language):
        text = context.split('.')[0] if audio[0][0] == 0 else 'Stop.'
        output = model.generate([text], asr.sampling_params)[0].outputs[0]
        return [SimpleNamespace(text=output.text, language=language)]

    model = SimpleNamespace(generate=generate)
    processor = SimpleNamespace(tokenizer=SimpleNamespace(encode=str.split))
    asr = SimpleNamespace(model=model, processor=processor, sampling_params=Sampling(), transcribe=transcribe)
    return asr, None, 'native', None

main(engine_builder=build)
"""
    context = default_context()
    inputs = [
        {"op": "transcribe", "segment_id": segment, "language": "English", "context": context,
         "audio_float32_b64": base64.b64encode(sample * 11520).decode()}
        for segment, sample in enumerate((b"\x00\x00\x00\x00", b"\x00\x00\x00?"))
    ]
    inputs.append({"op": "close"})
    process = subprocess.run([sys.executable, "-c", script, "--model-dir", "unused"],
        input="\n".join(map(json.dumps, inputs)) + "\n", text=True, capture_output=True, check=True,
        env={**os.environ, "PYTHONPATH": str(worker), "STREAMINGCOMMAND_ASR_PROMPT_ECHO_GUARD": str(int(enabled))})
    ready, echo, stop, closed = map(json.loads, process.stdout.splitlines())
    assert ready["engine_count"] == 1
    assert all(row["ok"] for row in (ready, echo, stop, closed))
    assert echo["raw_decoded"] == context.split(".")[0]
    assert echo["generations"][0]["generated_texts"] == [echo["raw_decoded"]]
    assert echo["text"] == ("" if enabled else echo["raw_decoded"])
    assert ("prompt_echo" in echo) == enabled
    assert stop["text"] == "Stop."
    assert "prompt_echo" not in stop
