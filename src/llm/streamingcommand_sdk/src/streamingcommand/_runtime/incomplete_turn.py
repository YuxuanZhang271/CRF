"""Conservative evidence shared by acoustic pause holds and command continuation."""

import re
import unicodedata


_PUNCTUATION = ' .!?。！？,，、;；…'
_PREFIXES = {
    'give': re.compile(r'give(?: me)?(?: (?:the|a|an))?'),
    'track': re.compile(r'(?:track|follow)(?: (?:the|a|an))?'),
    'bend': re.compile(r'bend'),
    'turn': re.compile(r'turn'),
    'move': re.compile(r'move(?: (?:the|it|to|to the))?'),
    'put': re.compile(r'put(?: (?:the|a|an|支|it|it in|it on))?'),
    'camera': re.compile(r'(?:[幫帮]我)?(?:把|[將将])\s*(?:[嗰那呢這这][個个]|支)?'),
    'give_han': re.compile(r'(?:[給给]|[攞拿]|[俾畀])我\s*(?:[嗰那呢這这][個个]|一[個个]|支)?'),
}
_ACTIONS = {
    'bend': {'bend'}, 'turn': {'bend', 'self rotate'}, 'move': {'move'},
    'put': {'move'}, 'camera': {'move', 'bend'},
}
_ENGLISH_DIRECTIONS = re.compile(
    r'(?:to (?:the )?)?(up|down|left|right|forward|backward|back)(?: (?:a bit|a little|slightly))?')
_HAN_DIRECTIONS = {
    '左': 'left', '右': 'right', '上': 'up', '下': 'down',
    '前': 'forward', '後': 'backward', '后': 'backward',
}
_CAMERA_DIRECTIONS = re.compile(
    r'(?:[鏡镜][頭头]|內窺鏡|内窥镜|scope)\s*(?:向|往)([左右上下前後后])(?:[移轉转]|少少|一[點点])?')


def normalize(text):
    return ' '.join(unicodedata.normalize('NFKC', text).casefold().split()).strip(_PUNCTUATION)


def incomplete_prefix(text):
    """Require a command-shaped phrase that consists solely of an unfinished lead-in."""
    prefix = normalize(text)
    prefix = re.sub(r'(?:[ ,]+(?:um|uh|er)|[ ,]*[呃嗯])$', '', prefix).strip(_PUNCTUATION)
    return next((kind for kind, pattern in _PREFIXES.items() if pattern.fullmatch(prefix)), None)


def continuation_slots(kind, text, candidates):
    """Describe the missing slot only when this suffix lexically supplies it."""
    suffix = normalize(text)
    if kind in ('give', 'give_han', 'track'):
        target = re.sub(r'^(?:the|a|an) ', '', suffix)
        found = next((word for word in candidates.get('T', ()) if normalize(word) == target != 'none'), None)
        if found and len(target.split()) <= 3:
            return {'I': {'track' if kind == 'track' else 'give'}, 'T': {found}}
        return None
    if kind not in _ACTIONS:
        return None
    if match := _ENGLISH_DIRECTIONS.fullmatch(suffix):
        direction = {'back': 'backward'}.get(match[1], match[1])
    elif kind in ('put', 'camera') and (match := _CAMERA_DIRECTIONS.fullmatch(suffix)):
        direction = _HAN_DIRECTIONS[match[1]]
    elif kind == 'put' and re.fullmatch(r'scope\s*褪[後后](?:少少|啲)?', suffix):
        direction = 'backward'
    else:
        return None
    return {'I': _ACTIONS[kind], 'P': {direction}}


def join_text(prefix, suffix):
    prefix = prefix.strip().rstrip(_PUNCTUATION)
    suffix = suffix.strip()
    if prefix and suffix and ord(prefix[-1]) > 127 and ord(suffix[0]) > 127:
        return prefix + suffix
    return prefix + ' ' + suffix
