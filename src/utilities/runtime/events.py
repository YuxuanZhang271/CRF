"""Best-effort delivery to the optional session recorder.

Only the producer boundary is isolated. Explicit start/stop requests and device
operations retain their normal error and acknowledgement paths.
"""

import logging
import threading
import time


log = logging.getLogger('RecordingEvents')
_lock = threading.Lock()
_last_warning = {}


def _report(kind):
    # Avoid flooding diagnostics on a broken high-rate source. The recording
    # log handler ignores this message so a failing console sink cannot recurse.
    now = time.monotonic()
    with _lock:
        if now - _last_warning.get(kind, -float('inf')) < 5:
            return
        _last_warning[kind] = now
    log.exception('Recorder failed to accept %s', kind, extra={'skip_recording': True})


def record_event(recorder, kind, data, **media):
    if recorder is None:
        return
    try:
        recorder.event(kind, data, **media)
    except Exception:
        _report(kind)


def recording_active(recorder):
    if recorder is None:
        return False
    try:
        return recorder.status()['active']
    except Exception:
        _report('status')
        return False
