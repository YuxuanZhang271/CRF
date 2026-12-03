"""Experimental bounded endpoint extension using already scheduled acoustic evidence."""
from .endpoint_commit_bounded import BoundedYueEndpointCommitSession


MIXED_PAUSE_LIMIT_MS = 360


def _language_pair(hint):
    pair = hint.get('temporal_language_queries') or {}
    current = pair.get('current') or hint
    rolling = pair.get('rolling') or {}
    return (current.get('native_language_tag'), current.get('language_probability', 0),
            rolling.get('native_language_tag'), rolling.get('language_probability', 0))


class MixedLeadInEndpointSession(BoundedYueEndpointCommitSession):
    """Defer a short mixed-language lead-in briefly, without blocking audio reception."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._last_yue_end = None
        self.stats.update(mixed_pause_holds=0, mixed_pause_resumptions=0,
                          mixed_pause_vetoes=0, mixed_pause_timed_out=0)

    def _emit(self, event):
        if event['type'] == 'transcript.final':
            current, confidence, rolling, recent_confidence = _language_pair(event.get('acoustic_language_hint') or {})
            if current == 'yue' and (confidence >= .85 or
                                     (confidence >= .5 and rolling == 'yue' and recent_confidence >= .90)):
                self._last_yue_end = round(event['vad_estimated_speech_end_ms'] * 16)
        super()._emit(event)

    def _submit_final(self, reason):
        active = self._active
        if reason != 'vad_silence' or self.endpoint_samples >= MIXED_PAUSE_LIMIT_MS * 16:
            return super()._submit_final(reason)
        quiet = self._cursor - active['last_voice_end']
        if self._cursor - active['start'] >= self.max_segment_samples:
            return super()._submit_final('max_segment')
        anchor = active.get('mixed_pause_anchor')
        if anchor is not None and anchor != active['last_voice_end']:
            self.stats['mixed_pause_resumptions'] += 1
            active.pop('mixed_pause_anchor')
        if not active.get('mixed_pause_considered'):
            active['mixed_pause_considered'] = True
            if self._eligible_lead_in(active):
                active['mixed_pause_anchor'] = active['last_voice_end']
                self.stats['mixed_pause_holds'] += 1
        if active.get('mixed_pause_anchor') == active['last_voice_end']:
            task = active.get('language_prefetch')
            if task is not None and task.done() and not self._mixed_evidence(task):
                self.stats['mixed_pause_vetoes'] += 1
            elif quiet < MIXED_PAUSE_LIMIT_MS * 16:
                return
            else:
                self.stats['mixed_pause_timed_out'] += 1
            self.stats['endpoint_wait_added_ms'] += (quiet - self.endpoint_samples) / 16
        super()._submit_final(reason)

    def _eligible_lead_in(self, active):
        span = active['last_voice_end'] - active['start']
        if (not 700 * 16 <= span <= 1400 * 16 or self._last_yue_end is None
                or not 0 < active['start'] - self._last_yue_end <= 3000 * 16):
            return False
        task = active.get('language_prefetch')
        if task is not None and task.done():
            return self._mixed_evidence(task)
        if task is not None and self.asr.status.get('mixed_pause_pending_evidence'):
            return True
        # When the existing CPU LID is still in flight, an already published
        # streaming language tag can permit a short provisional hold.
        hint = self._sdk_states.get(active['id'], {}).get('language_hint', {})
        return task is not None and hint.get('native_language') == 'English' and hint.get('text_nonempty', False)

    @staticmethod
    def _mixed_evidence(task):
        if task.cancelled() or task.exception() is not None:
            return False
        current, confidence, rolling, recent_confidence = _language_pair(task.result())
        return current == 'en' and .55 <= confidence < .92 and rolling == 'yue' and recent_confidence >= .70


class ClosedUtteranceEndpointSession(MixedLeadInEndpointSession):
    """Keep a closed first utterance separate after an already-observed resumption."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stats['endpoint_closure_vetoes'] = 0

    def _emit(self, event):
        if event['type'] == 'transcript.final' and event['segment_id'] in self._links:
            self._veto_closed_utterance(event)
        super()._emit(event)

    def _veto_closed_utterance(self, event):
        """Use the existing final and current acoustic query at publication time."""
        current, confidence, _, _ = _language_pair(event.get('acoustic_language_hint') or {})
        detected = event.get('detected_language')
        expected = {'English': 'en', 'Cantonese': 'yue'}.get(detected)
        text = event['text'].strip().rstrip('”」』\'")）')
        if (expected is None or current != expected or confidence < .97
                or not text.endswith(('.', '。', '!', '！', '?', '？'))
                or text.endswith('...')):
            return
        target = self._links.pop(event['segment_id'])
        self._group_start.pop(target, None)
        event['endpoint_join_veto'] = {'target_segment_id': target, 'detected_language': detected,
                                      'acoustic_language_probability': confidence}
        self.stats['endpoint_closure_vetoes'] += 1
        self.stats['endpoint_continuations'] -= 1

