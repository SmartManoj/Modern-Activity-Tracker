"""Do Not Disturb on my phone, over wireless adb (Developer options > Wireless debugging)."""

import os
import socket
import struct
import subprocess
import threading
import time
from dotenv import load_dotenv
load_dotenv()

MDNS_GROUP, MDNS_PORT = '224.0.0.251', 5353
ADB_SERVICE = '_adb-tls-connect._tcp.local'   # the service that Wireless debugging announces
SRV = 33


def _adb(*args, timeout=15):
    # no console window, as the tracker runs under pythonw
    try:
        result = subprocess.run(['adb', *args], capture_output=True, text=True, timeout=timeout,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    except FileNotFoundError:
        raise RuntimeError('Phone: adb is not installed, or it is not in PATH') from None
    return result.returncode, (result.stdout + result.stderr).strip()


def _devices():
    # {serial: state} of the devices that adb knows
    _, out = _adb('devices')
    return dict(line.split('\t', 1) for line in out.splitlines()[1:] if '\t' in line)


def _read_name(data, pos):
    # a DNS name at pos, and the position after it (names can point back to earlier names)
    labels, end = [], None
    while data[pos]:
        if data[pos] & 0xC0 == 0xC0:
            end = end or pos + 2
            pos = (data[pos] & 0x3F) << 8 | data[pos + 1]
            continue
        labels.append(data[pos + 1:pos + 1 + data[pos]].decode(errors='replace'))
        pos += 1 + data[pos]
    return '.'.join(labels), end or pos + 1


def _service_ports(data):
    # {service name: port} from the SRV records of an mDNS answer
    counts = struct.unpack('>4H', data[4:12])
    pos = 12
    for _ in range(counts[0]):
        pos = _read_name(data, pos)[1] + 4
    ports = {}
    for _ in range(sum(counts[1:])):
        name, pos = _read_name(data, pos)
        rtype, _, _, length = struct.unpack('>HHIH', data[pos:pos + 10])
        pos += 10
        if rtype == SRV:
            ports[name] = struct.unpack('>H', data[pos + 4:pos + 6])[0]
        pos += length
    return ports


def find_wireless_debugging(phone_ip, wait=3):
    # Ask over mDNS, as adb does, where the phone's Wireless debugging listens: returns (service name, port), or None when it is off.
    # The port changes each time Wireless debugging turns on. The phone answers only multicast queries from port 5353.
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.connect((phone_ip, MDNS_PORT))   # no packet: only finds this PC's address on the phone's network
    my_ip = probe.getsockname()[0]
    probe.close()
    query = struct.pack('>6H', 0, 0, 1, 0, 0, 0) + b''.join(
        bytes([len(label)]) + label.encode() for label in ADB_SERVICE.split('.')) + b'\0' + struct.pack('>HH', 12, 1)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(('', MDNS_PORT))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(MDNS_GROUP) + socket.inet_aton(my_ip))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(my_ip))
        sock.settimeout(0.2)
        start = time.monotonic()
        asked = 0
        while time.monotonic() - start < wait:
            if time.monotonic() - start >= asked:
                sock.sendto(query, (MDNS_GROUP, MDNS_PORT))   # again each second: a phone in power save can miss one
                asked += 1
            try:
                data, sender = sock.recvfrom(9000)
            except (socket.timeout, ConnectionResetError):
                continue
            if sender[0] != phone_ip or not data[2] & 0x80:   # not the phone, or a query
                continue
            for name, port in _service_ports(data).items():
                if name.endswith('.' + ADB_SERVICE):
                    return name.removesuffix('.local'), port
        return None
    finally:
        sock.close()


def _phone():
    # adb's serial for my phone (PHONE_IP in .env); connects to it when adb has no working connection
    phone_ip = os.getenv('PHONE_IP')
    if not phone_ip:
        raise RuntimeError('PHONE_IP is not set in .env')
    found = find_wireless_debugging(phone_ip)
    if not found:
        raise RuntimeError(f'Phone {phone_ip}: Wireless debugging is off')
    service, port = found
    address = f'{phone_ip}:{port}'
    devices = _devices()
    # adb names a connection that it found by mDNS after the service, and a connection by "adb connect" after the address
    serial = next((name for name in (service, address) if devices.get(name) == 'device'), None)
    if not serial:
        _, out = _adb('connect', address)
        if _devices().get(address) != 'device':
            raise RuntimeError(f'Phone: adb connect {address}: {out}')
        serial = address
    # An old connection to the phone that no longer works makes "adb" without -s (and scrcpy) fail with "more than one device"
    same_phone = (phone_ip + ':', service.split('.')[0].rsplit('-', 1)[0] + '-')   # its address, or "adb-<serial number>-"
    for name, state in devices.items():
        if name != serial and state != 'device' and name.startswith(same_phone):
            _adb('disconnect', name)
    return serial


_lock = threading.Lock()
_wanted = None


def set_dnd(on):
    # Do Not Disturb on or off. "priority" is what the phone's own DND switch does: alarms still ring.
    # Calls in overlapping threads run one at a time, and each sends the newest wish, so the last call wins.
    global _wanted
    _wanted = on
    with _lock:
        code, out = _adb('-s', _phone(), 'shell', 'cmd', 'notification', 'set_dnd', 'priority' if _wanted else 'off')
        if code or out:
            raise RuntimeError(f'Phone DND: {out or f"exit code {code}"}')


ZEN_MODES = {0: 'off', 1: 'priority only', 2: 'total silence', 3: 'alarms only'}


def dnd_mode():
    _, out = _adb('-s', _phone(), 'shell', 'settings', 'get', 'global', 'zen_mode')
    return ZEN_MODES.get(int(out), out)


if __name__ == '__main__':
    # python phone.py [find | on | off]: with no word, shows the DND mode
    import sys
    if sys.argv[1:] == ['find']:
        print(find_wireless_debugging(os.getenv('PHONE_IP')))
    else:
        if sys.argv[1:] in (['on'], ['off']):
            set_dnd(sys.argv[1] == 'on')
        print('DND:', dnd_mode())
