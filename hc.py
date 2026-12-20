from datetime import datetime
import os,subprocess
from time import sleep
from dotenv import load_dotenv
import json
import tinytuya
from atomberg_local import control_fan, control_fan_speed
load_dotenv()

# last on/off and fan speed sent to the ceiling fan and the tubelight, kept in a file so that a reload keeps it
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'device_state.json')
state = {'fan': False, 'light': False, 'speed': 1}
try:
    with open(STATE_FILE) as file:
        state.update(json.load(file))
except (OSError, ValueError):
    pass

def _save():
    with open(STATE_FILE, 'w') as file:
        json.dump(state, file)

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
    return _toggle('fan', control_fan)

def set_fan(on):
    _set('fan', control_fan, on)

def set_fan_speed(speed):
    # run the ceiling fan at this speed (1 to 6); the speed command also turns it on
    control_fan_speed(speed)
    state['fan'] = True
    state['speed'] = speed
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