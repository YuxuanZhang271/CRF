import json
from pathlib import Path

from streamingcommand._runtime.asr_codeswitch_bias import MARKER as PRIOR_MARKER
from streamingcommand._runtime.asr_yue_recognition import (MARKER, compact_request_policy,
                                                          global_position_policy, policy, water_contrast_policy)


def request(tag, duration_ms, language, probability=.98):
    return dict(
        pcm=bytes(duration_ms * 32), language=language, context='',
        acoustic_hint={
            'native_language_tag': tag, 'language_probability': probability,
            'acoustic_speech_evidence': {'speech_confirmed': True, 'speech_frames': 25},
        },
    )


def test_water_review_adds_only_short_chinese_requests():
    short_chinese = request('zh', 1300, 'Chinese')
    current = water_contrast_policy(**short_chinese)
    assert json.loads(current['context'].removeprefix(MARKER))['water_only']
    assert current['language'] == 'Chinese'
    assert not current['reuse_stream_prefix']

    for args in (request('en', 800, 'English'), request('zh', 1900, 'Chinese'),
                 request('zh', 1400, 'Chinese', probability=.70)):
        assert water_contrast_policy(**args) == policy(**args)


def test_yue_review_preserves_the_original_bank_and_context():
    args = request('yue', 1400, 'Cantonese')
    before, after = policy(**args), water_contrast_policy(**args)
    assert before['model_variant'] == after['model_variant'] == 'mix75'
    baseline_settings = json.loads(before['context'].removeprefix(MARKER))
    settings = json.loads(after['context'].removeprefix(MARKER))
    assert settings.pop('protect_water_contrasts')
    assert settings == baseline_settings


def test_compact_request_matches_legacy_policy_with_separate_prompt_fields():
    for args in (request('yue', 1400, 'Cantonese'), request('zh', 1300, 'Chinese')):
        old, current = global_position_policy(**args), compact_request_policy(**args)
        arbitration = json.loads(old['context'].removeprefix(MARKER))
        context = arbitration.pop('baseline_context')
        assert arbitration == current['arbitration']
        if context.startswith(PRIOR_MARKER):
            prior = json.loads(context.removeprefix(PRIOR_MARKER))
            context = prior.pop('context')
            # Normalize tuples through JSON, as the worker receives arrays.
            assert prior == json.loads(json.dumps(current['domain_prior']))
        else:
            assert 'domain_prior' not in current
        assert context == current['context']
        assert old['language'] == current['language']
        assert old.get('model_variant') == current.get('model_variant')


def test_water_review_accepts_only_the_complete_target_and_protects_yue_negatives(monkeypatch):
    import streamingcommand.workers

    monkeypatch.syspath_prepend(str(Path(streamingcommand.workers.__path__[0])))
    from streamingcommand.workers.yue_recognition_rules import (
        protects_water_contrast, short_squeeze, short_water_ambiguity)

    for text in ('積水。', '吸水。', '即水', '噴水。', '幫手吸少少水'):
        assert protects_water_contrast(text)
        assert not short_squeeze(text)
    assert short_water_ambiguity('積水。')
    assert not short_water_ambiguity('吸一點水。')
    assert not short_water_ambiguity('噴水。')
    assert short_squeeze('擠水。')
    assert short_squeeze('挤水')
    assert not short_squeeze('唔好擠水')
    assert not short_squeeze('擠水、積水、吸水、噴水。')
