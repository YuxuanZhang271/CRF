"""Run the shared standalone console against this broker's local state."""
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
from utilities.mqtt_broker.standalone.console import Console, main as run_console, now_ms


def main():
    run_console(home=HERE, http_port=8080, websocket=False)


if __name__ == '__main__':
    main()
