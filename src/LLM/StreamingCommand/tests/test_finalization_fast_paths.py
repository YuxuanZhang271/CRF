import asyncio
from types import SimpleNamespace

import pytest
import torch

from streamingcommand import StreamingConfig
from streamingcommand._runtime import acoustic_speech, device_policy, paths
from streamingcommand._runtime.streaming import StreamingSession
from streamingcommand.backends import build_backends
from streamingcommand.resources import ModelStore
from streamingcommand.workers.asr_cuda_graph import GreedyAccelerator
from streamingcommand.workers.qwen_asr_backend import Qwen3ASRConfig, Qwen3ASRForConditionalGeneration


def tiny_model():
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(41)
        config = Qwen3ASRConfig(thinker_config={
            'audio_config': {'num_mel_bins': 16, 'encoder_layers': 1, 'encoder_attention_heads': 2,
                             'encoder_ffn_dim': 64, 'd_model': 32, 'output_dim': 32,
                             'downsample_hidden_size': 8, 'max_source_positions': 96},
            'text_config': {'vocab_size': 128, 'hidden_size': 32, 'intermediate_size': 64,
                            'num_hidden_layers': 2, 'num_attention_heads': 4, 'num_key_value_heads': 2,
                            'head_dim': 8, 'max_position_embeddings': 128,
                            'rope_scaling': {'rope_type': 'default', 'mrope_section': [2, 1, 1]}},
            'audio_token_id': 120, 'audio_start_token_id': 121,
        })
        return Qwen3ASRForConditionalGeneration(config).eval()


@torch.inference_mode()
@pytest.mark.parametrize('adapted', [False, True])
def test_last_position_projection_preserves_prompt_cache_and_greedy_tokens(adapted):
    model = tiny_model()
    if adapted:
        projection = model.thinker.model.layers[0].self_attn.q_proj
        down = torch.full((2, 32), .01)
        up = torch.full((32, 2), .02)
        projection.register_forward_hook(lambda _, args, output: output + args[0] @ down.T @ up.T)
    tokens = torch.tensor([[1, 2, 3, 4, 5, 6, 7]])
    inputs = {'input_ids': tokens, 'attention_mask': torch.ones_like(tokens)}
    full = model.thinker(**inputs, use_cache=True)
    last = model.thinker(**inputs, use_cache=True, logits_to_keep=1)
    assert last.logits.shape == (1, 1, 128)
    torch.testing.assert_close(full.logits[:, -1:], last.logits)
    for a, b in zip(full.past_key_values.layers, last.past_key_values.layers, strict=True):
        assert torch.equal(a.keys, b.keys) and torch.equal(a.values, b.values)
    torch.testing.assert_close(model.thinker(**inputs, labels=tokens, logits_to_keep=1).logits,
                               full.logits)

    def bias(input_ids, scores):
        assert scores.dtype == torch.float32
        scores[:, 60 + input_ids.shape[-1] % 4] += 1
        return scores

    expected = model.generate(**inputs, max_new_tokens=5, do_sample=False, use_cache=True,
                              logits_processor=[bias]).sequences[:, tokens.shape[-1]:]
    actual = GreedyAccelerator(model, mode='greedy', last_logit_only=True).generate(
        inputs, 5, logits_processor=bias)
    assert torch.equal(expected, actual)


@torch.inference_mode()
def test_text_prefix_can_feed_a_suffix_with_the_same_absolute_positions():
    model = tiny_model().thinker
    tokens = torch.tensor([[2, 3, 5, 7, 11, 13, 17]])
    mask = torch.ones_like(tokens)
    each = model(input_ids=tokens, attention_mask=mask, use_cache=True)
    split = 4
    prefix = model(input_ids=tokens[:, :split], attention_mask=mask[:, :split], use_cache=True)
    cache_position = torch.arange(split, tokens.shape[1])
    suffix = model(input_ids=tokens[:, split:], attention_mask=mask, use_cache=True,
                   past_key_values=prefix.past_key_values, cache_position=cache_position)
    torch.testing.assert_close(each.logits[:, split:], suffix.logits)
    assert torch.equal(each.rope_deltas, suffix.rope_deltas)


@pytest.mark.asyncio
@pytest.mark.parametrize('resume', [False, True])
async def test_bank_lookahead_drops_a_stale_pause_and_only_plans_from_received_pcm(resume):
    calls = []

    def variant(pcm, start, end, hint):
        assert start == 0 and end == 7840 and len(pcm) == end * 2
        assert pcm[:4800 * 2] == bytes([17]) * 9600
        assert not any(pcm[4800 * 2:])
        return 'base'

    async def select(name, segment):
        calls.append((name, segment))
        return {'shared_engine': {'variant': name}}

    asr = SimpleNamespace(predict_final_bank=variant, preselect_final_bank=select)
    session = StreamingSession(asr, None, endpoint_ms=240, endpoint_lookahead_ms=60, preview_mode='off')
    hint = asyncio.get_running_loop().create_future()
    hint.set_result({'temporal_language_queries': {}})
    active = {'id': 3, 'start': 0, 'last_voice_end': 4000, 'language_prefetch_voice_end': 4000,
              'pcm': bytearray([17]) * 9600, 'language_prefetch': hint}
    session._active = active
    session._maybe_preselect_bank(active, 800)
    if resume:
        active['last_voice_end'] = 4800
    await asyncio.gather(*session._language_tasks)
    assert calls == ([] if resume else [('base', 3)])


@pytest.mark.asyncio
async def test_v25_native_cuda_finalization_defaults_and_worker_overrides(monkeypatch, tmp_path):
    names = ('PHONO_NATIVE_LAST_LOGIT_ONLY', 'PHONO_NATIVE_BANK_LOOKAHEAD', 'PHONO_NATIVE_BIAS_GRAPH')
    for name in names:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(paths, '_overrides', {})
    monkeypatch.setattr(acoustic_speech, 'MODEL_DIR', acoustic_speech.MODEL_DIR)
    monkeypatch.setattr(device_policy, 'resolve_device', lambda device: (device, None))
    monkeypatch.setattr(ModelStore, 'ensure', lambda *_: tmp_path)
    for name in ('sha256.json', 'mid_tower_short_prototypes.npz', 'projected_short_prototypes.npz'):
        (tmp_path / name).touch()
    config = StreamingConfig.load(paths.ASSETS / 'presets/huggingface-release.json')
    config.command.enabled = False
    config.asr.device = 'cuda:0'

    default_asr, command = await build_backends(config)
    assert command is None
    assert [default_asr.worker_environment[name] for name in names] == ['1', '1', '1']
    assert default_asr.prefetch_final_bank

    for name in names:
        monkeypatch.setenv(name, '0')
    disabled_asr, _ = await build_backends(config)
    assert [disabled_asr.worker_environment[name] for name in names] == ['0', '0', '0']
    assert not disabled_asr.prefetch_final_bank

    for name in names:
        monkeypatch.delenv(name)
    config.asr.device = 'cpu'
    cpu_asr, _ = await build_backends(config)
    assert not any(name in cpu_asr.worker_environment for name in names)
    assert not cpu_asr.prefetch_final_bank
