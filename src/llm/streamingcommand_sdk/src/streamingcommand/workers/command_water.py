"""Water vocabulary shared by the ASR worker and the command transcript publisher."""
import re

_POOL = re.compile(r'[\W_]*[积積]\s*水[\W_]*')


def standalone_pool(text):
    return _POOL.fullmatch(text) is not None


def filter_transcript(event):
    """Reject a standalone description after any endpoint assembly, preserving raw ASR."""
    if event.get('type') != 'transcript.final' or not standalone_pool(event.get('text', '')):
        return event
    return {
        **event,
        'command_domain_filter': {'reason': 'standalone_water_pool', 'asr_text': event['text']},
        'text': '',
        'text_changed': bool(event['replace_from'] or event['retracted_characters']),
        'replace_from': 0,
        'replacement': '',
        'retracted_characters': event['replace_from'] + event['retracted_characters'],
    }
