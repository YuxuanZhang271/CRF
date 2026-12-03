import asyncio
import json
from pathlib import Path

from streamingcommand import StreamingASR, StreamingConfig
from streamingcommand._runtime.asr_yue_recognition import MARKER, global_position_policy, water_command_policy
from streamingcommand._runtime.asr_backend import FakeASR
from streamingcommand.workers.command_water import filter_transcript


def test_pool_filter_retracts_the_preview_and_retains_asr_diagnostics():
    event = {
        'type': 'transcript.final', 'text': '「積水。」', 'raw_decoded': 'language Chinese<asr_text>積水。',
        'replace_from': 2, 'replacement': '。', 'retracted_characters': 1,
    }
    filtered = filter_transcript(event)
    assert filtered['text'] == filtered['replacement'] == ''
    assert filtered['replace_from'] == 0 and filtered['retracted_characters'] == 3
    assert filtered['raw_decoded'] == event['raw_decoded']
    assert filtered['command_domain_filter']['asr_text'] == event['text']

    for text in ('把水挤出来', '噴水', '吸水。', '鏡頭上有積水', '積水 跟住向左'):
        other = {**event, 'text': text}
        assert filter_transcript(other) is other
    partial = {**event, 'type': 'transcript.partial'}
    assert filter_transcript(partial) is partial


def test_command_domain_prompt_does_not_promote_cantonese_pool_homophones():
    def route(tag, language, ms):
        return water_command_policy(
            pcm=bytes(ms * 32), language=language, context='',
            acoustic_hint={'native_language_tag': tag, 'language_probability': .99},
        )

    chinese = json.loads(route('zh', 'Chinese', 1600)['context'].removeprefix(MARKER))
    assert chinese['water_command']
    cantonese = json.loads(route('yue', 'Cantonese', 1600)['context'].removeprefix(MARKER))
    assert cantonese['protect_water_contrasts'] and 'water_command' not in cantonese
    assert route('en', 'English', 900) is None
    assert route('zh', 'Chinese', 2200) is None


def test_streaming_asr_reports_unresolved_standalone_pool_as_empty_final():
    class PoolASR(FakeASR):
        async def request(self, op, **kwargs):
            response = await super().request(op, **kwargs)
            if op == 'transcribe':
                response.update(text='积水。', raw_decoded='积水。')
            return response

    class VAD:
        def is_speech(self, frame, sample_rate):
            return frame[0:2] != b'\0\0'

    async def main():
        backend = PoolASR()
        backend.status['asr_profile'] = 'v22-water-command'
        config = StreamingConfig(endpoint_ms=120)
        async with StreamingASR(config, asr_backend=backend) as asr:
            async with asr.session(vad=VAD()) as session:
                await session.feed(b'\x01\x01' * 14000)
                await session.feed(bytes(7200))
                await session.finish()
                event, = [event async for event in session.events() if event['type'] == 'transcript.final']
                assert event['text'] == ''
                assert event['complete_audio_coverage']
                assert event['raw_decoded'] == '积水。'
                assert event['command_domain_filter']['asr_text'] == '积水。'

    asyncio.run(main())


def test_global_water_review_does_not_override_explicit_english_or_ordinary_auto():
    def route(language, probability):
        return global_position_policy(
            pcm=bytes(1000 * 32), language=language, context='',
            acoustic_hint={'native_language_tag': 'zh', 'language_probability': probability},
        )

    assert route('English', .999) is None
    ordinary = route(None, .99)
    assert ordinary['language'] is None
    strong = route(None, .999)
    assert strong['language'] == 'Chinese'
    settings = json.loads(strong['context'].removeprefix(MARKER))
    assert settings['water_only'] and settings['water_was_auto'] and settings['restored_positions']


def test_restored_transcript_review_preserves_direction_and_unambiguous_words(monkeypatch):
    import streamingcommand.workers

    monkeypatch.syspath_prepend(str(Path(streamingcommand.workers.__path__[0])))
    from streamingcommand.workers.yue_recognition_rules import (
        accept_restored_transcript_review, restored_transcript_review)

    assert restored_transcript_review('摸 down', 12000) == 'english-direction'
    assert accept_restored_transcript_review('english-direction', '摸 down', 'More down.')
    assert not accept_restored_transcript_review('english-direction', '摸 down', 'More up.')
    assert restored_transcript_review('摸 down', 32000) is None
    assert restored_transcript_review('Check that rectification is done.', 42000) is None
    chinese = '等陣再睇下 rectification 有冇漏字。'
    kind = restored_transcript_review(chinese, 42000)
    assert kind == 'mixed-transcription-term'
    assert accept_restored_transcript_review(kind, chinese, '等陣再睇下 recognition 有冇漏字。')
    assert not accept_restored_transcript_review(kind, chinese, '再睇下 recognition 有冇漏字。')
