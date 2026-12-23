"""Do Not Disturb on my phone, over wireless adb (Developer options > Wireless debugging)."""

import json
import os
import socket
import struct
import subprocess
import tempfile
import threading
import time
from dotenv import load_dotenv
load_dotenv()

MDNS_GROUP, MDNS_PORT = '224.0.0.251', 5353
ADB_SERVICE = '_adb-tls-connect._tcp.local'   # the service that Wireless debugging announces
SRV = 33


def _adb(*args, timeout=15):
    # The output goes to a file, not a pipe: when a command starts the adb server, the server keeps the pipe open,
    # and Python waits for its end forever (even after the timeout). No console window, as the tracker runs under pythonw.
    with tempfile.TemporaryFile() as output:
        try:
            result = subprocess.run(['adb', *args], stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                    timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
        except FileNotFoundError:
            raise RuntimeError('Phone: adb is not installed, or it is not in PATH') from None
        output.seek(0)
        return result.returncode, output.read().decode(errors='replace').replace('\r\n', '\n').strip()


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


def _adb_mdns(phone_ip):
    # What adb's own mDNS watch has heard from the phone: (service name, port), or None. It answers at once,
    # and it can hear the phone when the query above gets no answer (on 2026-12-23 it had the new port, the query had nothing).
    _, out = _adb('mdns', 'services')
    for line in out.splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[1] == ADB_SERVICE.removesuffix('.local') and fields[2].startswith(phone_ip + ':'):
            return f'{fields[0]}.{fields[1]}', int(fields[2].rsplit(':', 1)[1])
    return None


# the Wireless debugging port and mDNS name that worked last; the port stays the same until Wireless debugging turns off
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'phone.json')


def _connect(phone_ip, port):
    # adb connect: returns (serial or None, adb's message). First a quick TCP check, as adb waits long for an address that does not answer.
    address = f'{phone_ip}:{port}'
    try:
        socket.create_connection((phone_ip, port), timeout=2).close()
    except OSError as e:
        return None, str(e)
    _, out = _adb('connect', address)
    deadline = time.monotonic() + 3
    while (state := _devices().get(address)) not in ('device', None) and time.monotonic() < deadline:
        time.sleep(0.3)   # a new connection can need a moment before it is ready
    return (address if state == 'device' else None), out


def _names(phone_ip, service):
    # how adb's names for my phone start: its address (from "adb connect"), or "adb-<serial number>-" (found by mDNS)
    return (phone_ip + ':',) + ((service.split('.')[0].rsplit('-', 1)[0] + '-',) if service else ())


def _phone():
    # adb's serial for my phone (PHONE_IP in .env). Without a working adb connection, it connects to the last port first.
    # When that fails, it takes the port from adb's own mDNS watch, and then from its own mDNS query:
    # a phone with its screen off can miss mDNS queries.
    phone_ip = os.getenv('PHONE_IP')
    if not phone_ip:
        raise RuntimeError('PHONE_IP is not set in .env')
    try:
        with open(STATE_FILE) as file:
            saved = json.load(file)
    except (OSError, ValueError):
        saved = {}
    last = dict(saved)
    devices = _devices()
    # When the phone leaves the Wi-Fi, its connection stays in adb's list as "offline", and adb refuses a new one with the same name.
    # Then adb's mDNS watch cannot connect again when Wireless debugging comes back (on 2026-12-23 it was blocked for 4 minutes).
    same_phone = _names(phone_ip, last.get('service'))
    for name in [name for name, state in devices.items() if state == 'offline' and name.startswith(same_phone)]:
        _adb('disconnect', name)
        del devices[name]
    # adb names a connection by "adb connect" after the address, and a connection that it found by mDNS after the service.
    # The mDNS one is the one to keep: adb's mDNS watch connects it again by itself, also next to a connection by address.
    working = [name for name, state in devices.items() if state == 'device' and name.startswith(same_phone)]
    serial = next((name for name in working if not name.startswith(phone_ip + ':')), None) or next(iter(working), None)
    if not serial and last.get('port'):
        serial, _ = _connect(phone_ip, last['port'])
    if not serial:
        out = ''
        for find in (_adb_mdns, lambda ip: find_wireless_debugging(ip, wait=5)):
            found = find(phone_ip)
            if not found:
                continue
            last = {'service': found[0], 'port': found[1]}
            serial, out = (last['service'], '') if devices.get(last['service']) == 'device' else _connect(phone_ip, last['port'])
            if serial:
                break
        if not serial and out:
            raise RuntimeError(f'Phone: adb connect {phone_ip}:{last["port"]} failed: {out}')
        if not serial:
            raise RuntimeError(f'Phone {phone_ip}: no answer from Wireless debugging. Is it on?')
    if serial.startswith(phone_ip + ':'):
        last['port'] = int(serial.rsplit(':', 1)[1])
    if last != saved:
        with open(STATE_FILE, 'w') as file:
            json.dump(last, file)
    # A second connection to the phone makes "adb" without -s (and scrcpy) fail with "more than one device":
    # an old one that no longer works, or one by address next to the mDNS one (on 2026-12-23 both worked)
    same_phone = _names(phone_ip, last.get('service'))   # the service can be new
    for name in devices:
        if name != serial and name.startswith(same_phone):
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
