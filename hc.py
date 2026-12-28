from datetime import datetime
import os,subprocess
import threading
from time import sleep
from dotenv import load_dotenv
import json
import tinytuya
from atomberg_local import TARGET_IP as FAN_IP, control_fan as _send_fan_power, control_fan_speed as _send_fan_speed
load_dotenv()

# last on/off and fan speed sent to the ceiling fan and the tubelight, kept in a file so that a reload keeps it
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'device_state.json')
state = {'fan': False, 'light': False, 'speed': 1}
try:
    with open(STATE_FILE) as file:
        state.update(json.load(file))
except (OSError, ValueError):
    pass

_save_lock = threading.Lock()   # the fan and the tubelight get their commands in threads

def _save():
    with _save_lock, open(STATE_FILE, 'w') as file:
        json.dump(state, file)

def _answers_ping(ip):
    # Two pings, 1 s each. Only a real reply has "TTL=": Windows also counts "Destination host unreachable" as a reply.
    for _ in range(2):
        result = subprocess.run(['ping', '-n', '1', '-w', '1000', ip], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
        if b'TTL=' in result.stdout:
            return True
    return False

def _fan(send, value):
    # The fan gives no reply to its UDP commands, so a ping checks that it got them: it answers when it has power and is on the Wi-Fi.
    # With its switch on, its Wi-Fi can drop for some minutes: on 2026-12-28 it got no packet from 20:20:09 to at least 20:20:47.
    send(value)
    if not _answers_ping(FAN_IP):
        raise RuntimeError(f'Fan: no answer from {FAN_IP} (switch off, or Wi-Fi dropped)')

def answers(device):
    # True when the fan or the tubelight answers a ping
    return _answers_ping(FAN_IP if device == 'fan' else os.getenv('TUBELIGHT_IP'))

def control_fan(on):
    _fan(_send_fan_power, on)

def control_fan_speed(speed):
    _fan(_send_fan_speed, speed)

def _set(device, control, on):
    control(on)
    state[device] = on
    _save()

def _toggle(device, control):
    on = not state[device]
    _set(device, control, on)
    return on

def toggle_fan():
    # ceiling fan; returns True when it is now on
    on = not state['fan']
    set_fan(on)
    return on

def set_fan(on):
    # A pending speed (the fan missed the night command) goes with the next "on", so that the fan starts at that speed
    if on and state.get('pending_speed'):
        set_fan_speed(state['pending_speed'])
    else:
        _set('fan', control_fan, on)

def set_fan_speed(speed):
    # run the ceiling fan at this speed (1 to 6); the speed command also turns it on
    control_fan_speed(speed)
    state.update(fan=True, speed=speed)
    state.pop('pending_speed', None)
    _save()

def set_fan_speed_and_off(speed):
    # Off, but with this speed: the fan keeps its last speed and starts at it the next time it turns on.
    # The speed command also turns the fan on, so the off goes 2 s after it. The ping check comes only after the off:
    # a missed ping after the speed command must not stop the off, as the fan would then run all night.
    # The speed stays pending (also after a reload) until the fan surely has it: until then, the next "on" sends it.
    state['pending_speed'] = speed
    _save()
    _send_fan_speed(speed)
    sleep(2)
    control_fan(False)
    state.update(fan=False, speed=speed)
    state.pop('pending_speed', None)
    _save()

def _tubelight():
    # Crompton tubelight ("My Room Ceiling Light", Smart Life app) over Tuya local control; TUBELIGHT_* are in .env.
    # It does not answer broadcast ARP, so this PC has a permanent ARP entry for it (netsh interface ipv4 show neighbors).
    # Short timeouts: when the light is off at the wall, the tracker waits about 5 s, not 30 s.
    if not os.getenv('TUBELIGHT_KEY'):
        raise RuntimeError('TUBELIGHT_KEY is not set in .env')
    return tinytuya.Device(os.getenv('TUBELIGHT_ID'), os.getenv('TUBELIGHT_IP'), os.getenv('TUBELIGHT_KEY'), version=3.4,
                           connection_timeout=2, connection_retry_limit=2, connection_retry_delay=1)

def tubelight_is_on():
    # DP 20 is its on/off switch
    result = _tubelight().status()
    dps = result.get('dps', {}) if isinstance(result, dict) else {}
    if '20' not in dps:
        raise RuntimeError(f"Tubelight: {result.get('Error', 'no on/off state') if isinstance(result, dict) else 'no reply'}")
    return dps['20']

def control_tubelight(on):
    result = _tubelight().set_status(on, 20)
    if isinstance(result, dict) and 'Error' in result:
        raise RuntimeError(f"Tubelight: {result['Error']}")

def toggle_light():
    # voice and the app can also switch the tubelight, so start from its real state; returns True when it is now on
    state['light'] = tubelight_is_on()
    return _toggle('light', control_tubelight)

def set_light(on):
    _set('light', control_tubelight, on)

def toggle_standing_fan():
    for i in range(5):
        
        cmd = os.getenv('FAN_CMD')
        with open('ip.txt') as file:
            ip = file.read().strip()
        cmd = cmd.replace('{ip}',ip)
        print(cmd)
        output = subprocess.run(cmd,shell=True,stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout.decode('utf-8')
        if 'Unable to discover the device' not in output and 'Invalid IP' not in output:
            print(output)
            break
        import ipr
        print('Resolving IP')
        ipr.resolve_ip()
        sleep(1)

    with open('logs.txt','a') as file:
        print(datetime.now().strftime('%d-%b-%Y %I:%M:%p'),output,file=file)
    return 'Fan toggled'

if __name__ == '__main__':
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    print(toggle_fan())