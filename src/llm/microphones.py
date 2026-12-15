"""PortAudio inputs on the host PC, with a shared capture clock for dual mode."""

import asyncio
from contextlib import aclosing


def inputs():
    import sounddevice as sd
    hosts = sd.query_hostapis()
    return [{'id': i, 'name': d['name'], 'host': hosts[d['hostapi']]['name']}
            for i, d in enumerate(sd.query_devices()) if d['max_input_channels'] > 0]


def resolve(primary, reference):
    import sounddevice as sd
    main = sd.query_devices(primary, 'input')
    other = sd.query_devices(reference, 'input')
    if main['index'] == other['index'] or (
            main['hostapi'] != other['hostapi'] and main['name'] == other['name']):
        raise ValueError('Choose two different microphone devices.')
    return main['index'], other['index']


async def paired_audio(session, primary, reference, report):
    """Only the primary advances ASR. A lost reference must never stall it."""
    from streamingcommand.audio import microphone

    async def feed_reference():
        try:
            async with aclosing(microphone(reference, timestamped=True)) as audio:
                async for stamp, pcm in audio:
                    session.feed_reference(pcm, timestamp_ms=stamp)
            reason = 'Reference stream ended'
        except Exception as exc:
            reason = str(exc)
        await session.end_reference()
        report(reason)

    worker = asyncio.create_task(feed_reference())
    try:
        async with aclosing(microphone(primary, timestamped=True)) as audio:
            async for frame in audio:
                if worker.done():
                    worker.result()
                yield frame
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
