"""Manage only the Mosquitto child launched by this CRF session.

Adapted from ros2_ws/mqtt_broker/broker.py. The dashboard client also
monitors presence, so neither a second HTTP server nor a monitor is needed.
"""

from base64 import b64encode
from contextlib import contextmanager
import hashlib
import logging
from ipaddress import ip_address
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
from tempfile import NamedTemporaryFile

HERE = Path(__file__).resolve().parent


def mosquitto_runtime():
    executable = shutil.which('mosquitto')
    if executable:
        return executable
    for folder in (HERE / '.runtime', Path(os.getenv('ProgramFiles', r'C:\Program Files')) / 'mosquitto'):
        exe = folder / 'mosquitto.exe'
        if os.name == 'nt' and exe.is_file():
            return str(exe)
    raise RuntimeError('Mosquitto missing. Install it or supply mqtt_broker/.runtime.')


def write_private(path, text):
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(text)
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def password_entry(user, password):
    # Mosquitto's SHA512-PBKDF2 password file format.
    salt = secrets.token_bytes(12)
    rounds = 10000
    digest = hashlib.pbkdf2_hmac('sha512', password.encode(), salt, rounds)
    return f'{user}:$7${rounds}${b64encode(salt).decode()}${b64encode(digest).decode()}\n'


def gateway_password(host, directory=HERE.parents[2] / 'config', *, required=False):
    """Keep the named gateway account available alongside anonymous LAN access."""
    password = os.getenv('SN_MQTT_PASSWORD')
    if password or (ip_address(host).is_loopback and not required):
        return password
    path = directory / 'scrub-nurse.mqtt.secret'
    if not path.exists():
        with path.open('x', encoding='utf-8') as stream:
            stream.write(secrets.token_urlsafe(32))
    password = path.read_text(encoding='utf-8').strip()
    if not password:
        raise ValueError('Empty scrub-nurse.mqtt.secret')
    return password


def configure(folder, host, port, local_password, peer_password, *, allow_anonymous):
    acl = (HERE / 'acl.conf').read_text(encoding='utf-8')
    users = password_entry('flex-endo', local_password)
    if peer_password:
        users += password_entry('scrub-nurse', peer_password)
        # Mosquitto applies the rules before the first user to anonymous clients.
        gateway_rules = acl[:acl.index('user flex-endo\n')] if allow_anonymous else ''
        acl = gateway_rules + 'user scrub-nurse\n' + acl
    write_private(folder / 'acl.conf', acl)
    write_private(folder / 'passwd', users)
    write_private(folder / 'mosquitto.conf', (
        'set_tcp_nodelay true\npersistence false\nretain_available false\n'
        f'listener {port} {host}\n'
        f'allow_anonymous {"true" if allow_anonymous else "false"}\n'
        'password_file passwd\nacl_file acl.conf\n'
    ))


@contextmanager
def broker(host, port, *, state_dir=HERE / '.state', allow_anonymous=None):
    address = ip_address(host)
    if address.is_unspecified or address.is_multicast:
        raise ValueError('Use a specific local MQTT interface address.')
    executable = mosquitto_runtime()
    state_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (state_dir / 'broker.lock').open('a+b') as lock:
        if os.name == 'nt':
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Do not attach to an existing broker, even if it speaks MQTT.
        with socket.socket(socket.AF_INET6 if address.version == 6 else socket.AF_INET) as probe:
            if os.name == 'nt':
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind((str(address), port))
        password = secrets.token_urlsafe(32)
        peer_password = gateway_password(host, required=allow_anonymous is False)
        if allow_anonymous is None:
            # Legacy profiles only allowed anonymous loopback without a password.
            allow_anonymous = address.is_loopback and not peer_password
        if allow_anonymous and not address.is_loopback:
            logging.getLogger(__name__).warning(
                'Anonymous Scrub Nurse gateway access enabled on %s:%s. Use an isolated network.', host, port)
        configure(state_dir, address, port, password, peer_password, allow_anonymous=allow_anonymous)
        flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        process = subprocess.Popen(
            [executable, '-c', 'mosquitto.conf'], cwd=state_dir, creationflags=flags,
            start_new_session=os.name != 'nt',
        )
        try:
            yield process, password
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
