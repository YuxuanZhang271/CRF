"""Display work uses only idle capacity and leaves a language worker available."""
import asyncio

import pytest

from streamingcommand._runtime.acoustic_language import AcousticLanguageHint
from streamingcommand._runtime.pooled_acoustic_language import PooledAcousticLanguageHint


@pytest.mark.asyncio
async def test_pending_language_has_priority_and_one_worker_stays_free(monkeypatch):
    draft_entered = asyncio.Event()
    classify_entered = asyncio.Event()
    release = asyncio.Event()

    async def start_or_close(self): pass

    async def preview(self, pcm):
        draft_entered.set()
        await release.wait()
        return {'text': 'draft'}

    async def classify(self, pcm):
        classify_entered.set()
        await release.wait()
        return {'inference_ms': 2.0}

    for name, method in (('start', start_or_close), ('close', start_or_close),
                         ('preview', preview), ('classify', classify)):
        monkeypatch.setattr(AcousticLanguageHint, name, method)
    pool = PooledAcousticLanguageHint('cpu', int8=True, feature_dither=0.0)
    await pool.start()
    try:
        draft = pool.try_preview(b'aa')
        await asyncio.wait_for(draft_entered.wait(), 5)
        assert pool.try_preview(b'bb') is None
        hint = asyncio.create_task(pool.classify(b'cc'))
        await asyncio.wait_for(classify_entered.wait(), 5)
        assert not draft.done()
        assert pool.try_preview(b'dd') is None
        release.set()
        await asyncio.gather(draft, hint)
    finally:
        release.set()
        await pool.close()
