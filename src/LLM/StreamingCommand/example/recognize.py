"""Recognize a supplied recording with the StreamingCommand SDK."""

import argparse
import asyncio
from pathlib import Path

from streamingcommand import StreamingASR, StreamingCommand, StreamingConfig

EXAMPLE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = EXAMPLE_DIR / "settings.json"


async def recognize(
    audio_path: str | Path, config_path: str | Path = CONFIG_PATH, *, asr_only: bool = False
) -> None:
    """Initialize the SDK, read recognition events, and close the owned models."""
    audio_path = Path(audio_path).expanduser()
    if not audio_path.is_file():
        raise FileNotFoundError(f"Recording not found: {audio_path}")

    config = StreamingConfig.load(Path(config_path).expanduser())
    recognizer_class = StreamingASR if asr_only else StreamingCommand
    sdk = await recognizer_class.initialize(config=config)
    try:
        async for event in sdk.transcribe_file(audio_path):
            kind = event["type"]
            if kind == "transcript.final":
                print("[transcript.final]", event["text"])
            elif kind == "command.final":
                print("[command.final]", event["status"], event["slots"])
            elif kind.endswith(".error"):
                raise RuntimeError(f"{kind}: {event.get('error') or event}")
    finally:
        await sdk.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path)
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--asr-only", action="store_true")
    args = parser.parse_args()
    asyncio.run(recognize(args.audio, args.config, asr_only=args.asr_only))
