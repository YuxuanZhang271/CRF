from types import SimpleNamespace

import torch

from streamingcommand._runtime.acoustic_continuity import CausalContinuity
from streamingcommand.workers.qwen_asr_backend.modeling_qwen3_asr import SinusoidsPositionEmbedding


def test_audio_position_buffer_is_restored_without_becoming_checkpoint_state():
    module = SinusoidsPositionEmbedding(16, 32)
    expected = module.positional_embedding.clone()
    pointer = module.positional_embedding.data_ptr()
    module.positional_embedding.zero_()
    module.restore_after_checkpoint_load()
    assert torch.equal(module.positional_embedding, expected)
    assert pointer == module.positional_embedding.data_ptr()
    assert 'positional_embedding' not in module.state_dict()


def test_restored_position_gate_preserves_short_water_and_cantonese():
    continuity = CausalContinuity.__new__(CausalContinuity)
    continuity.history = [
        {'language': 'English', 'end': 15400},
        {'language': 'English', 'end': 34800},
    ]
    long = SimpleNamespace(start_sample=36000, pcm=bytes(24_000 * 3))
    short = SimpleNamespace(start_sample=36000, pcm=bytes(16_000 * 2))
    hint = {'native_language_tag': 'zh', 'language_probability': .82}
    assert continuity.english_audio_positions(short, 'English', hint, False)
    assert continuity.english_audio_positions(long, None, hint, True)
    assert not continuity.english_audio_positions(long, None, hint, False)
    assert not continuity.english_audio_positions(short, None, hint, True)
    assert not continuity.english_audio_positions(long, 'Cantonese', hint, True)
