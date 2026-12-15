"""Run the standalone MQTT broker for the voice host and two robot arms."""

import argparse
from ipaddress import ip_address
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import sysconfig
from tempfile import NamedTemporaryFile

if os.name == 'nt':
    import msvcrt
else:
    import fcntl


HERE = Path(__file__).resolve().parent


def lock_state(lock):
    # Closing the file releases the lock, including on process exit.
    if os.name == 'nt':
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def mosquitto_runtime():
    broker = shutil.which('mosquitto')
    env = os.environ.copy()
    if broker:
        return broker, env

    runtime = HERE / '.runtime'
    if os.name == 'nt':
        for directory in (runtime, HERE.parent / '.runtime', Path(env.get('ProgramFiles', r'C:\Program Files')) / 'mosquitto'):
            broker = directory / 'mosquitto.exe'
            if broker.is_file():
                return str(broker), env
        raise RuntimeError('Install Mosquitto for Windows or place mosquitto.exe and its DLLs in .runtime.')

    broker = runtime / 'usr/sbin/mosquitto'
    if not broker.is_file() or not os.access(broker, os.X_OK):
        raise RuntimeError('Mosquitto is required. On Ubuntu, install it with sudo apt install mosquitto.')
    multiarch = sysconfig.get_config_var('MULTIARCH')
    libraries = [runtime / 'usr/lib', runtime / 'lib']
    if multiarch:
        libraries = [directory / multiarch for directory in libraries] + libraries
    search_path = [str(directory) for directory in libraries if directory.is_dir()]
    if env.get('LD_LIBRARY_PATH'):
        search_path.append(env['LD_LIBRARY_PATH'])
    env['LD_LIBRARY_PATH'] = os.pathsep.join(search_path)
    return str(broker), env


def write_private(path, text):
    # Mosquitto sees only complete config files.
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(text)
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def prepare_config(args, state_dir):
    write_private(state_dir / 'acl.conf', (HERE / 'acl.conf').read_text(encoding='utf-8'))
    settings = [
        'set_tcp_nodelay true',
        'persistence false',
        'retain_available false',
        f'listener {args.port} {args.bind}',
        'allow_anonymous true',
        'acl_file acl.conf',
    ]
    if args.tls_cert is not None:
        settings.extend((f'certfile {args.tls_cert}', f'keyfile {args.tls_key}'))
    write_private(state_dir / 'mosquitto.conf', '\n'.join(settings) + '\n')


def run_broker(args):
    try:
        if __package__:
            from .presence import PresenceMonitor
        else:
            from presence import PresenceMonitor
    except ModuleNotFoundError as error:
        if error.name != 'paho':
            raise
        raise RuntimeError('Heartbeat monitoring requires paho-mqtt. Run python -m pip install paho-mqtt.') from error

    broker, env = mosquitto_runtime()
    state_dir = args.state_dir.expanduser().resolve()
    state_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (state_dir / 'broker.lock').open('a+b') as lock:
        try:
            lock_state(lock)
        except (BlockingIOError, PermissionError) as error:
            raise RuntimeError(f'A broker is already using {state_dir}') from error
        presence = PresenceMonitor(args.bind, args.port, args.tls_cert)
        prepare_config(args, state_dir)

        protocol = 'TLS' if args.tls_cert else 'TCP'
        print(f'MQTT {protocol} listener: {args.bind}:{args.port}', flush=True)
        print('MQTT clients connect without a username or password.', flush=True)
        process = subprocess.Popen(
            [broker, '-c', 'mosquitto.conf'], cwd=state_dir, env=env,
            start_new_session=os.name != 'nt',
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0,
        )

        stop_requested = False

        def forward_signal(signum, _frame):
            nonlocal stop_requested
            # Windows Popen cannot forward SIGINT. Let the cleanup block stop the child.
            if os.name == 'nt':
                stop_requested = True
            else:
                process.send_signal(signum)

        signal.signal(signal.SIGINT, forward_signal)
        signal.signal(signal.SIGTERM, forward_signal)
        if os.name == 'nt':
            signal.signal(signal.SIGBREAK, forward_signal)
        try:
            presence.start()
            while not stop_requested and process.poll() is None:
                presence.announce()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait()
            presence.client.disconnect()
            presence.client.loop_stop()
        if stop_requested:
            return 0
        status = process.returncode
        return status if status >= 0 else 128 - status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bind', type=ip_address, default='127.0.0.1', help='Listener address (default: loopback)')
    parser.add_argument('--port', type=int, default=1883, help='Listener port (default: 1883)')
    parser.add_argument('--state-dir', type=Path, default=HERE / '.state', help='Runtime configuration directory')
    parser.add_argument('--tls-cert', type=Path, help='Server certificate or full chain in PEM format')
    parser.add_argument('--tls-key', type=Path, help='Server private key in PEM format')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('--port must be between 1 and 65535')
    if (args.tls_cert is None) != (args.tls_key is None):
        parser.error('--tls-cert and --tls-key must be supplied together')
    if args.tls_cert is not None:
        args.tls_cert = args.tls_cert.expanduser().resolve()
        args.tls_key = args.tls_key.expanduser().resolve()
        for path in (args.tls_cert, args.tls_key):
            if not path.is_file() or '\n' in str(path) or '\r' in str(path):
                parser.error('TLS certificate and key must be readable files')
    try:
        return run_broker(args)
    except (OSError, UnicodeError, RuntimeError) as error:
        print(f'Broker startup failed: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
