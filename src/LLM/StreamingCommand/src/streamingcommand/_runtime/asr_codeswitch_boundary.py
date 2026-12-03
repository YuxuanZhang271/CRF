"""Boundary-protected compact/classifier/phrase ASR context comparisons."""
import json
from .asr_codeswitch import GLOSSARY
from .asr_codeswitch_bias import MARKER, eligible
from .asr_codeswitch_banks import CLASSIFIERS, configure as configure_metadata
from .asr_codeswitch_prior6 import PHRASES
from .asr_codeswitch_verbs import VERBS

PROFILES = ('control', 'boundary_classifier40', 'boundary_classifier60', 'boundary_phrases60')


def boundary_request(profile, *, pcm, acoustic_hint, language, context):
    """Return the prompt and token prior separately for a qualifying audio window."""
    if profile not in PROFILES:
        raise ValueError(profile)
    if profile == 'control' or not eligible(pcm, acoustic_hint, language):
        return None
    short = len(pcm) <= 32000
    context = GLOSSARY if short else (PHRASES if profile == 'boundary_phrases60' else GLOSSARY + CLASSIFIERS)
    weight = 4. if short else float(profile[-2:]) / 10
    return dict(language=language, context=context, reuse_stream_prefix=False,
                domain_prior=dict(words=VERBS, weight=weight),
                audit=dict(profile=profile, weight=weight, boundary_prior_guard=True, short_context=short,
                           source='current_or_recent_causal_yue_acoustic_evidence',
                           extra_audio_wait_ms=0, additional_decoding_passes=0, reference_or_hypothesis_used=False))


def legacy_prior(request):
    """Encode the legacy context envelope for archived profile workers."""
    prior = request.pop('domain_prior')
    request['context'] = MARKER + json.dumps({'context': request['context'], **prior}, ensure_ascii=False)
    return request


def policy(profile, **kwargs):
    request = boundary_request(profile, **kwargs)
    return legacy_prior(request) if request else None


def configure(asr, profile):
    """Install the boundary guard and tag the chosen diagnostic variant in worker status."""
    configure_metadata(asr, 'control')
    if profile not in PROFILES:
        raise ValueError(profile)
    if profile != 'control':
        asr.final_request_policy = lambda **kwargs: policy(profile, **kwargs)
    asr.status['experimental_codeswitch_profile'] = profile
    asr.status['boundary_prior_guard'] = True
    return asr
