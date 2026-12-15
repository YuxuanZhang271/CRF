"""Request routing for the native ASR's guarded Cantonese recognition."""
import json

from .asr_canto_fusion import policy as fusion

MARKER = '__PHONO_SAME_ENCODER_ARBITRATION__'


def policy(**kwargs):
    return _policy(False, **kwargs)


def water_contrast_policy(**kwargs):
    return _policy(True, **kwargs)


def water_command_policy(**kwargs):
    return _policy(True, water_command=True, **kwargs)


def global_position_policy(**kwargs):
    return _policy(True, water_command=True, restored_positions=True, **kwargs)


def compact_request_policy(**kwargs):
    return _policy(True, water_command=True, restored_positions=True, structured=True, **kwargs)


def _policy(water_contrast, *, water_command=False, restored_positions=False, structured=False, **kwargs):
    choice = fusion('fusion75', structured=structured, **kwargs)
    hint = kwargs['acoustic_hint'] or {}
    pair = hint.get('temporal_language_queries') or {}
    current = pair.get('current') or hint
    recent = pair.get('rolling') or {}
    probability = current.get('language_probability', 0)
    clearly_yue = current.get('native_language_tag') == 'yue' and (
        probability >= .85 or probability >= .5 and recent.get('native_language_tag') == 'yue'
        and recent.get('language_probability', 0) >= .95)
    length = len(kwargs['pcm'])
    if (water_contrast and current.get('native_language_tag') == 'zh' and probability >= .85
            and length <= 1800 * 32 and kwargs['language'] in (None, 'Chinese', 'Cantonese')):
        choice = choice or dict(context=kwargs['context'], language=kwargs['language'], audit={})
        settings = dict(water_only=True)
        if water_command:
            settings['water_command'] = True
        if restored_positions:
            settings['restored_positions'] = True
            settings['water_was_auto'] = choice['language'] is None
            if choice['language'] is None and probability >= .995:
                choice = {**choice, 'language': 'Chinese'}
        return _request(choice, settings, 'short-water-contrast', structured=structured)
    if choice is None:
        return None
    if not clearly_yue or choice.get('model_variant') not in (None, 'v15', 'mix75'):
        return choice
    if length > 6 * 32000:
        return choice
    acoustic = hint.get('acoustic_speech_evidence') or {}
    short = length <= 1200 * 32
    weak_short = short and (probability < .85 or acoustic.get('speech_frames', 0) < 15)
    settings = dict(trace=None, short=short, weak_short=weak_short, early=True)
    if water_contrast:
        settings['protect_water_contrasts'] = True
    if restored_positions:
        settings['restored_positions'] = True
    return _request(choice, settings, 'arbitration-early', structured=structured)


def _request(choice, settings, request, *, structured):
    result = {**choice, 'reuse_stream_prefix': False,
              'audit': {**choice['audit'], 'adapted_request': request}}
    if structured:
        result['arbitration'] = settings
    else:
        result['context'] = MARKER + json.dumps({'baseline_context': choice['context'], **settings}, ensure_ascii=False)
    return result
