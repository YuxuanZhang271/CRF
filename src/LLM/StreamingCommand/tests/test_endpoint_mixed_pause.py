import asyncio
from types import SimpleNamespace

from streamingcommand._runtime.endpoint_mixed_pause import ClosedUtteranceEndpointSession, MixedLeadInEndpointSession
from streamingcommand._runtime.session_profiles import endpoint_policy
from streamingcommand._runtime.streaming import FRAME_BYTES, FRAME_SAMPLES, StreamingSession


class SilentVAD:
    def is_speech(self, frame, sample_rate):
        return False


async def emit(event):
    pass


def request(now_ms, session, *, voice_end_ms=None):
    """Advance the test audio clock while retaining each sample in the decode window."""
    active = session._active
    session._cursor = now_ms * 16
    active['pcm'] = bytes((session._cursor - active['start']) * 2)
    if voice_end_ms is not None:
        active['last_voice_end'] = voice_end_ms * 16
    session._submit_final('vad_silence')


def pending_lead_in():
    backend = SimpleNamespace(status={'endpoint_commit_policy': 'yue_observed_continuation_380ms',
                                      'mixed_pause_limit_ms': 360})
    session = MixedLeadInEndpointSession(backend, emit, vad=SilentVAD())
    session._last_yue_end = 1000 * 16
    future = asyncio.get_running_loop().create_future()
    session._active = {'id': 7, 'start': 1800 * 16, 'last_voice_end': 2720 * 16,
                       'last_voice_received': 1, 'language_prefetch': future}
    session._sdk_states[7] = {'language_hint': {'native_language': 'English', 'text_nonempty': True}}
    return session, future


def mixed_hint(english_confidence):
    return {'temporal_language_queries': {
        'current': {'native_language_tag': 'en', 'language_probability': english_confidence},
        'rolling': {'native_language_tag': 'yue', 'language_probability': .8},
    }}


def test_short_mixed_lead_in_wait_is_bounded():
    async def check():
        session, evidence = pending_lead_in()
        request(2960, session)
        assert not session._finals
        evidence.set_result(mixed_hint(.75))
        request(3060, session)
        assert not session._finals
        request(3080, session)
        assert len(session._finals) == 1
        assert session.stats['mixed_pause_timed_out'] == 1
        assert session.stats['endpoint_wait_added_ms'] == 120
        assert endpoint_policy(session.asr, 240)['max_conditional_wait_ms'] == 120
        assert 'mixed_pause_limit_ms' not in endpoint_policy(session.asr, 360)

    asyncio.run(check())


def test_resumption_uses_one_full_window_with_the_normal_tail():
    async def check():
        session, first_evidence = pending_lead_in()
        request(2960, session)
        assert not session._finals
        first_evidence.set_result(mixed_hint(.75))
        request(3660, session, voice_end_ms=3420)
        assert session.stats['mixed_pause_resumptions'] == 1
        assert session.stats['endpoint_wait_added_ms'] == 0
        final, = session._finals
        assert (final.start_sample, final.end_sample) == (1800 * 16, 3660 * 16)
        assert len(final.pcm) == (3660 - 1800) * 32

    asyncio.run(check())


def test_confident_english_is_not_held():
    async def check():
        session, evidence = pending_lead_in()
        evidence.set_result(mixed_hint(.99))
        request(2960, session)
        assert len(session._finals) == 1
        assert session.stats['mixed_pause_holds'] == 0

    asyncio.run(check())


def test_pending_mixed_evidence_does_not_require_an_english_preview():
    async def check():
        session, evidence = pending_lead_in()
        session.asr.status['mixed_pause_pending_evidence'] = True
        session._sdk_states[7]['language_hint']['native_language'] = 'Cantonese'
        request(2960, session)
        assert not session._finals
        evidence.set_result(mixed_hint(.99))
        request(2980, session)
        assert len(session._finals) == 1
        assert session.stats['mixed_pause_vetoes'] == 1
        assert session.stats['endpoint_wait_added_ms'] == 20

    asyncio.run(check())


def test_closed_utterance_veto_requires_matching_current_evidence():
    session = ClosedUtteranceEndpointSession(SimpleNamespace(status={}), emit, vad=SilentVAD())

    for language, confidence, text, veto in (
        ('en', .99, 'Look left.', True),
        ('en', .99, 'Look to', False),
        ('en', .99, 'Look to...', False),
        ('yue', .99, 'Look left.', False),
        ('en', .94, 'Look left.', False),
    ):
        session._links = {7: 8}
        session._group_start = {7: 1600, 8: 1600}
        session.stats['endpoint_continuations'] = 1
        event = {'segment_id': 7, 'text': text, 'detected_language': 'English',
                 'acoustic_language_hint': {'temporal_language_queries': {
                     'current': {'native_language_tag': language, 'language_probability': confidence},
                     'rolling': {'native_language_tag': 'en', 'language_probability': .99},
                 }}}
        session._veto_closed_utterance(event)
        assert ('endpoint_join_veto' in event) == veto
        assert (7 not in session._links) == veto
        assert (8 not in session._group_start) == veto
        assert session.stats['endpoint_continuations'] == int(not veto)


def test_closure_is_available_only_where_continuation_is_enabled():
    backend = SimpleNamespace(status={'endpoint_commit_policy': 'yue_observed_continuation_380ms',
                                      'mixed_pause_limit_ms': 360, 'endpoint_closure_veto': True})
    assert endpoint_policy(backend, 240)['endpoint_closure_veto']
    assert endpoint_policy(backend, 360)['endpoint_closure_veto']
    assert 'mixed_pause_limit_ms' not in endpoint_policy(backend, 360)
    assert 'endpoint_closure_veto' not in endpoint_policy(backend, 500)


def test_fixed_lookahead_observes_resumption_and_preserves_decoder_tail():
    class FrameVAD:
        def is_speech(self, frame, rate):
            return frame[0] != 0

    for resume, expected_end_ms in ((False, 1040), (True, 1320)):
        session = StreamingSession(SimpleNamespace(status={}), emit, vad=FrameVAD(),
                                   preview_mode="off", endpoint_lookahead_ms=40)
        for _ in range(40):
            session._frame(b"\x01" * FRAME_BYTES, FRAME_SAMPLES)
        for _ in range(13):
            session._frame(bytes(FRAME_BYTES), FRAME_SAMPLES)
        assert not session._finals
        if resume:
            session._frame(b"\x01" * FRAME_BYTES, FRAME_SAMPLES)
        for _ in range(14 if resume else 1):
            session._frame(bytes(FRAME_BYTES), FRAME_SAMPLES)
        final, = session._finals
        assert (final.start_sample, final.end_sample) == (0, expected_end_ms * 16)
        assert len(final.pcm) == expected_end_ms * 32
        assert session._cursor - final.end_sample == 40 * 16
        assert session._ring[0][0] == final.end_sample
