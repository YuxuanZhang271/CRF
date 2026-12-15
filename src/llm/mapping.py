"""Translate resolved I/T/P slots into the existing CRF task vocabulary."""

TOOLS = {
    'surgical clip': 'clip', 'curved grasper': 'curved_grasper',
    'forceps': 'forceps', 'gauze': 'gauze', 'laparoscopic scissors': 'laparoscopic_scissors',
    'mayo scissors': 'mayo_scissors', 'needle holder': 'needle_holder',
    'straight grasper': 'straight_grasper',
}


def scrub_task(slots):
    """Return a remote dashboard index and gateway target, or None for local intents."""
    intent, target = slots.get('I'), slots.get('T')
    if intent not in ('grab', 'give') and not (intent == 'reset' and target == 'scrub nurse'):
        return None
    if slots.get('P') not in (None, 'none'):
        raise ValueError('Scrub Nurse commands cannot include a direction.')
    if intent == 'reset':
        return 1, None
    if target in ('scissor', 'scissors'):
        raise ValueError('Specify laparoscopic scissors or mayo scissors.')
    if target not in TOOLS:
        raise ValueError('Grab and Give require a supported instrument name.')
    return (17 if intent == 'grab' else 18), TOOLS[target]


def task_for(slots):
    intent, target, direction = (slots.get(k) for k in ('I', 'T', 'P'))
    if intent == 'stop':
        return 0
    if intent == 'reset' and target == 'endoscope' and direction == 'none':
        return 12
    if target != 'none' and intent != 'track':
        raise ValueError(f'Target {target!r} is unsupported for {intent!r}.')
    simple = {'zoom in': 3, 'zoom out': 4, 'bird view': 11, 'reset': 12,
              'clean lens': 13, 'spray water': 14, 'spray air': 15, 'track': 16}
    if intent in simple and direction == 'none':
        return simple[intent]
    directions = {'move': {'forward': 1, 'backward': 2},
                  'bend': {'up': 5, 'down': 6, 'left': 7, 'right': 8},
                  'self rotate': {'left': 9, 'right': 10}}
    if direction in directions.get(intent, {}):
        return directions[intent][direction]
    raise ValueError('The recognized intent and direction do not map to a CRF task.')
