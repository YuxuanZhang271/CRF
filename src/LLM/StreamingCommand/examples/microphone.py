import asyncio
from pathlib import Path

from streamingcommand import StreamingCommand


async def main():
    """Open the example configuration and print final microphone results."""
    config = Path(__file__).resolve().parents[1] / "example" / "settings.json"
    async with StreamingCommand(config_path=config) as recognizer:
        async for event in recognizer.listen():
            if event["type"] in ("transcript.final", "command.final", "command.error"):
                print(event)


if __name__ == "__main__":
    asyncio.run(main())
