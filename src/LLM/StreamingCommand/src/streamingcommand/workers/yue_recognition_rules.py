"""Guard alternative ASR results using acoustics and command-bearing words."""
import re
import unicodedata

from yue_opencc.opencc import OpenCC

_FOLD = OpenCC("t2s")


def tokens(text):
    text = text.removesuffix('（近似）')
    text = _FOLD.convert(unicodedata.normalize('NFKC', text)).lower()
    return re.findall(r"[\u3400-\u9fff]|[a-z]+(?:'[a-z]+)?|[0-9]+", text)


def short_water_ambiguity(text):
    return ''.join(tokens(text)) in {'积水', '吸水', '剂水', '吉水', '即水'}


def short_squeeze(text):
    return tokens(text) == ['挤', '水']


def protects_water_contrast(text):
    # Cantonese 即/積 and one reading of 唧 share the sound zik1.
    return bool(re.search(r'[積积吸噴喷].{0,4}水', text)) or ''.join(tokens(text)) == '即水'


def restored_transcript_review(text, samples):
    if samples <= 16000 * 1.2 and '摸' in text:
        words = tokens(text)
        if len(words) == 2 and words[0] == '摸' and words[1] in {'up', 'down', 'left', 'right'}:
            return 'english-direction'
    if '漏字' in text and 'rectification' in tokens(text):
        return 'mixed-transcription-term'
    return None


def accept_restored_transcript_review(kind, baseline, alternative):
    before, after = tokens(baseline), tokens(alternative)
    if kind == 'english-direction':
        return after in (['more', before[1]], ['move', before[1]])
    return after == ['recognition' if word == 'rectification' else word for word in before]



STOP = re.compile(r'\bstop\b|停', re.I)
CRITICAL = re.compile(r'\b(?:push|pull|rotate|track|bend|reset|left|right|up|down|in|out)\b|[推拉入退褪轉转左左右上下]|支鏡返|返返', re.I)
BACK = re.compile(r'\b(?:backward|back)\b|褪|[向退往]後|[向退往]后', re.I)
PULL = re.compile(r'\bpull\b|拉出', re.I)
TURN = re.compile(r'\bturn\b', re.I)
SCOPE = re.compile(r'\bscope\b', re.I)
AMBIGUOUS_RETRACT = re.compile(r'[論论吞][後后]')
NEGATION = re.compile(r"唔好|唔|冇|未|不要|\b(?:don't|not|never)\b", re.I)


def family(text):
    if STOP.search(text):
        return 'stop'
    if re.search(r'[擠挤唧].{0,8}水', text):
        return 'water'
    if re.search(r'褪', text):
        return 'retract'
    if re.search(r'洗.*(?:[鏡镜]|scope|lens)', text, re.I):
        return 'wash'
    if re.search(r'\bput\b.*\bscope\b', text, re.I):
        return 'mixed'
    return None


def cost(observation, label, feature='full'):
    key = 'neighbors' if feature == 'full' else 'subsequence_neighbors'
    name = 'distance' if feature == 'full' else 'subsequence'
    options = observation.get(key, {}).get(label, [])
    return options[0][name] if options else 2.


def preference(baseline, alternative, middle, projected, *, restored_positions=False):
    label = family(alternative)
    if (label is None or tokens(baseline) == tokens(alternative) or STOP.search(baseline)
            or bool(NEGATION.search(baseline)) != bool(NEGATION.search(alternative))):
        return False
    mid, final = (cost(row, label) for row in (middle, projected))
    negative_mid = min(cost(middle, tag) for tag in ('stop', 'negative'))
    negative_final = min(cost(projected, tag) for tag in ('stop', 'negative'))
    local = cost(projected, label, 'local')
    local_negative = min(cost(projected, tag, 'local') for tag in ('stop', 'negative'))
    if label == 'stop':
        competition = min(cost(projected, tag) for tag in ('negative', 'mixed', 'retract', 'water', 'wash'))
        return mid <= .32 and final <= .28 and competition - final >= .06 and len(tokens(alternative)) == 1
    if label == 'retract':
        if TURN.search(baseline) and not TURN.search(alternative):
            return False
        if BACK.search(baseline):
            return min(mid, final, local) <= .36
        if CRITICAL.search(baseline):
            return local <= .20 and local_negative - local >= .075
        if (restored_positions and SCOPE.search(baseline) and SCOPE.search(alternative)
                and AMBIGUOUS_RETRACT.search(baseline)):
            return min(mid, final, local) <= .39
        return mid <= .37 and negative_mid - mid >= .008
    if label == 'water':
        list_echo = len(re.split('[、，,]', baseline)) >= 6
        if re.search(r'[噴喷]', baseline) or (CRITICAL.search(baseline) and not list_echo):
            return False
        if '水' in baseline:
            return local <= .27 and (mid <= .39 or final <= .37)
        return mid <= .32 and final <= .30 and mid < negative_mid and final < negative_final
    if label == 'wash':
        return not CRITICAL.search(baseline) and final <= .40 and negative_final - final >= .025
    if label == 'mixed':
        return not PULL.search(baseline) and final <= .36 and negative_final - final >= .065
    return False

