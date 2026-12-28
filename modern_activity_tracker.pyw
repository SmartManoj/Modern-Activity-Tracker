import threading
from contextlib import contextmanager
from pyrogram import Client, raw
import traceback
from pymsgbox import alert, prompt
from datetime import *
from tkinter import *
from tkinter import ttk
import os
import json
from time import monotonic, sleep
from hc import toggle_fan, toggle_light, set_fan, set_light, set_fan_speed, set_fan_speed_and_off, answers as device_answers, state as device_state
from notify import notify_after_eat
from sys_utils import set_mute, monitor_off
from phone import set_dnd as set_phone_dnd
from dotenv import load_dotenv
load_dotenv()

account = 'kurigram_session'

def _load_proxy():
    """Return a fake-TLS MTProto proxy dict for Kurigram, or None.

    Used when the network blocks Telegram directly. Source: TG_PROXY env var
    in the form 'server:port:secret', else working_proxy.txt. Kurigram reads
    the secret as-is (hex or base64, with its 'ee' marker).
    """
    val = os.getenv('TG_PROXY')
    if not val and os.path.exists('working_proxy.txt'):
        with open('working_proxy.txt') as f:
            val = f.read().strip()
    if not val:
        return None
    try:
        server, port, secret = val.split(':')
    except ValueError:
        return None
    return dict(scheme='mtproxy', hostname=server, port=int(port), secret=secret)

app = Client(account, api_id=os.getenv('API_ID'), api_hash=os.getenv('API_HASH'),
             proxy=_load_proxy(), no_updates=True)

@contextmanager
def telegram():
    """Connect to Telegram only for the calls inside the block.

    Do not keep the client connected between clicks. Its event loop runs only
    during a call, so on the next call Kurigram finds its 10 s read timeout
    expired, restarts the session, and the call waits out a 15 s request timeout.
    """
    app.connect()
    try:
        yield
    finally:
        app.disconnect()

# save bio to file for later use
def fetch_bio():
    with telegram():
        chat = app.get_chat('@' + username)
    current_bio = (chat.bio or '').split('|')[-1].strip()
    with open('bio.txt', 'w') as file:
        file.write(current_bio)
    return current_bio

# check if username.txt exists
if os.path.exists('username.txt'):
    with open('username.txt', 'r') as file:
        username = file.read()
else:
    with telegram():
        username = app.get_me().username
    with open('username.txt', 'w') as file:
        file.write(username)

# check if bio.txt exists
if os.path.exists('bio.txt'):
    with open('bio.txt', 'r') as file:
        current_bio = file.read()
else:
    current_bio = fetch_bio()

# choices Eating, Sleeping, Yoga, Bathing, Sun bathing
# tkinter button for choosing the activity
root = Tk()
buttons = []
activities = [
    'Sunbathe',
    'Bathe',
    'Oil bathe',
    'Do yoga',
    'Sleep',
    'Eat',
    'Walk',
    'Work',
    'Play',
    'Meeting',
    'Outdoor meeting',
    'Custom',
    'Screen',
]
# activities in my room: the fan is on, and the tubelight too when it is dark
IN_ROOM = ['work', 'meeting']
in_room = False   # I am in my room now: Work, Meeting, or Eat with Ctrl+click (eating in my room)

# the tubelight's hours: 6 PM to 7 AM (in hours; 17.5 would be 5:30 PM)
DARK_FROM, DARK_UNTIL = 18, 7

def at_hour(now, hours):
    # the clock time on the day of "now" for a time in hours, for example 17.5 -> 17:30
    return now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(hours=hours)

def is_dark(now):
    return now >= at_hour(now, DARK_FROM) or now < at_hour(now, DARK_UNTIL)

# Sleep from 8 PM to 7 AM (the night sleep) sets the fan to speed 2 and then off. The fan keeps its last speed,
# so Work starts it at speed 2 in the cool morning.
NIGHT_FROM, NIGHT_FAN_SPEED = 20, 2

def is_night(now):
    return now >= at_hour(now, NIGHT_FROM) or now < at_hour(now, DARK_UNTIL)

last_index = None
testing = 0
last_activity_ts = None
last_activity = None
# humanize time
import humanize
def humanize_time(seconds):
    return humanize.precisedelta(seconds, minimum_unit='minutes')

def activity_text(activity):
    # 'work' -> 'working', 'do yoga' -> 'doing yoga', 'meeting' -> 'in a meeting', 'outdoor meeting' -> 'in an outdoor meeting', 'rest due to fever' -> 'resting due to fever'
    # meetings first: 'outdoor' contains 'do'
    if activity.endswith('meeting'):
        return f"in {'an' if activity[0] in 'aeiou' else 'a'} {activity}"
    if 'do' in activity:
        return activity.replace('do','doing')
    # split due and add ing
    if 'due' in activity:
        _ = activity.split(' due')
        return _[0] + 'ing due' + _[1]
    return activity+'ing' if activity[-1] != 'e' else activity[:-1]+'ing'

def enter_custom_activity():
    # options
    options = ['rest due to fever']
    # add option as numbered list
    text = 'Enter custom activity\n'
    for k,i in enumerate(options):
        text += f'{k+1}. {i}\n'
    # get option number
    try:
        i = prompt(text=text, title='Custom activity', default='1')
        if i.isdigit():
            option = int(i)
            return options[option-1]
        else:
            return i
    except Exception as e:
        alert('MAT'+str(e))
        with open('logs.txt', 'a') as file:
            e=traceback.format_exc()
            print(e, file=file)
        return None

def update_telegram_profile(new_bio, custom_emoji_id):
    try:
        with open('logs.txt', 'a') as file:
            file.write(f'{datetime.now()}: About to update profile with bio: {new_bio}\n')
        with telegram():
            app.update_profile(bio=new_bio)
            if custom_emoji_id:
                app.invoke(raw.functions.account.UpdateEmojiStatus(
                    emoji_status=raw.types.EmojiStatus(document_id=custom_emoji_id)))
    except Exception as e:
        alert('MAT'+str(e))
        with open('logs.txt', 'a') as file:
            e=traceback.format_exc()
            print(e, file=file)

def publish_activity():
    # share the last activity before today and today's activities with the public activity page
    path = os.getenv('ACTIVITY_JSON')
    if not path:
        return
    try:
        with open('modern_activity_tracker.txt') as file:
            lines = [line.strip() for line in file if line.strip()]
        today = datetime.now().strftime('%d-%b-%Y')
        first = next((k for k, line in enumerate(lines) if line.startswith(today)), len(lines))
        with open(path, 'w') as file:
            json.dump({'log': lines[max(first - 1, 0):]}, file)
    except Exception as e:
        with open('logs.txt', 'a') as file:
            e=traceback.format_exc()
            print(e, file=file)

def set_activity(index, in_my_room=False):
    # in_my_room: Eat with Ctrl+click (eating in my room), so the fan and the tubelight do as for Work
    try:
        global last_activity_ts
        global last_activity
        global current_activity, last_index, in_room
        current_activity = activities[index].lower()
        with open('current_activity.txt', 'w') as file:
            file.write(current_activity)
        if current_activity == 'screen' and 1:
            monitor_off()
            return
        if last_activity == 'eat' and 1:
            # run in new thread
            threading.Thread(target=notify_after_eat).start()
        if current_activity == 'custom':
            current_activity = enter_custom_activity()
        timestamp = datetime.now()
        # Work and Meeting turn the fan on, and every other activity turns it off (Sleep at night: at speed 2); when it is dark, the tubelight does the same
        in_room = current_activity in IN_ROOM or in_my_room
        if current_activity == 'sleep' and is_night(timestamp):
            switch_fan_off_at_speed(NIGHT_FAN_SPEED)
        else:
            switch_fan(in_room)
        if is_dark(timestamp):
            switch_light(in_room)

        dnd_activities = ['eat','sleep', 'do yoga', 'bathe', ]
        if current_activity in dnd_activities:
            if current_activity == 'sleep' and 1:
                with open('logs.txt', 'a') as log:
                    log.write(f'{datetime.now()}: About to call monitor_off() for {current_activity}\n')
                # monitor_off()
            with open('logs.txt', 'a') as log:
                log.write(f'{datetime.now()}: monitor_off() completed for {current_activity}\n')
            with open('logs.txt', 'a') as log:
                log.write(f'{datetime.now()}: About to call set_mute(True) for {current_activity}\n')
            set_mute(True)
            with open('logs.txt', 'a') as log:
                log.write(f'{datetime.now()}: set_mute(True) completed for {current_activity}\n')
            switch_phone_dnd(True)
        elif last_activity in dnd_activities:
            with open('logs.txt', 'a') as log:
                log.write(f'{datetime.now()}: About to call set_mute(False) for {last_activity}\n')
            set_mute(False)
            with open('logs.txt', 'a') as log:
                log.write(f'{datetime.now()}: set_mute(False) completed for {last_activity}\n')
            switch_phone_dnd(False)
        ts = timestamp.strftime('%I:%M %p')
        date = datetime.now().strftime('%d-%b-%Y %I:%M:%p')
        if last_index is not None:
            buttons[last_index].config(bg='brown')
        buttons[index].config(bg='green')
        
        # Prepare the new bio and emoji status
        new_bio = f'Went to {current_activity} at {ts}'
        if current_bio:
            new_bio += ' | ' + current_bio
            
        custom_emojis = {
            'sunbathe': 5431766464040283359, # 😎
            'bathe': 5336864316912051427, # 🛀
            'oil bathe': 5469629946534043706, # 🛁
            'do yoga': 5253555484811610534, # 🧘
            'sleep': 5440456175017532988, # 😴
            'eat': 5224200886581992369, # 😋
            'walk': 5420631872994553493, # 🚶
            'work': 5319161050128459957, # 👨‍💻
            'meeting': 5253507424127557691, # 📞 (Retro Emoji)
            'outdoor meeting': 5395732581780040886, # 🤝 (Kawaii Emoji)
            'play': 5251537923924306335, # 👀
        }
        custom_emoji_id = custom_emojis.get(current_activity)
        
        try:
            update_telegram_profile(new_bio, custom_emoji_id)
        except Exception as e:
            alert('MAT'+str(e))
            with open('logs.txt', 'a') as file:
                e=traceback.format_exc()
                print(e, file=file)
                
        if not testing:
            with open('modern_activity_tracker.txt', 'a') as file:
                print(date, current_activity, file=file, sep=', ')
            publish_activity()
        print(current_activity)
        last_index = index
        # set label text
        
        activity_label.config(text=f"You are now {activity_text(current_activity)}{' in your room' if in_my_room else ''} from {ts}")
        # set last activity timestamp
        
        if last_activity_ts is not None:
            time_elapsed = timestamp - last_activity_ts
            last_activity_label.config(text=f'Last activity: {last_activity} for {humanize_time(time_elapsed)}')
        last_activity_ts = timestamp
        # set last activity
        last_activity = current_activity
    except Exception as e:
        alert(f'MAT: {str(e)}')
        with open('logs.txt', 'a') as file:
            e=traceback.format_exc()
            print(e, file=file)


def restore_last_activity():
    # after a reload, show the last logged activity again, so that the next click continues from it
    # (sound back on after Eat, Sleep, Do yoga or Bathe, and the after-eat notification)
    global current_activity, last_activity, last_activity_ts, last_index, in_room
    if not os.path.exists('modern_activity_tracker.txt'):
        return
    try:
        with open('modern_activity_tracker.txt') as file:
            lines = [line.strip() for line in file if line.strip()][-2:]
        entries = []
        for line in lines:
            date, activity = line.split(', ', 1)
            entries.append((datetime.strptime(date, '%d-%b-%Y %I:%M:%p'), activity))
    except Exception as e:
        with open('logs.txt', 'a') as file:
            e=traceback.format_exc()
            print(e, file=file)
        return
    if not entries:
        return
    timestamp, activity = entries[-1]
    names = [a.lower() for a in activities]
    last_index = names.index(activity) if activity in names else names.index('custom')
    buttons[last_index].config(bg='green')
    activity_label.config(text=f"You are now {activity_text(activity)} from {timestamp.strftime('%I:%M %p')}")
    if len(entries) == 2:
        last_activity_label.config(text=f'Last activity: {entries[0][1]} for {humanize_time(timestamp - entries[0][0])}')
    current_activity = last_activity = activity
    in_room = activity in IN_ROOM   # the log does not tell eating in my room from Eat
    last_activity_ts = timestamp


# fan and light switches: green when on and brown when off, as the activity buttons, and gray when the device did not answer
device_toggles = {'fan': toggle_fan, 'light': toggle_light}
device_buttons = {}
fan_speed_box = None   # the fan's speed dropdown: 0 is off
no_answer = set()   # the devices that did not answer their last command: switch off, or Wi-Fi dropped
RETRY_MS = 30 * 1000   # after a failed command from an activity or the clock, a ping checks the device this often,
ANSWER_WAIT = 10 * 60   # for up to this many seconds, and the command goes once more when the device answers
device_commands = {'fan': 0, 'light': 0}   # commands so far: a command (or its second try) does not go when a newer one came
device_locks = {'fan': threading.Lock(), 'light': threading.Lock()}

def show_device_state(device):
    device_buttons[device].config(bg='dim gray' if device in no_answer else 'green' if device_state[device] else 'brown')
    if device == 'fan' and fan_speed_box is not None:
        # the dropdown shows the speed while the fan is on, and 0 while it is off
        fan_speed_box.set(device_state['speed'] if device_state['fan'] else 0)

def send_to_device(device, what, command, retry=False, alert_error=False, second_try=False):
    # In a thread, so that a device without power does not freeze the window (the tubelight waits about 5 s, the fan's ping 2 s).
    # Tk calls stay in the main thread. A device gets one command at a time, and a command that a newer one overtook does not go.
    # A failed command turns the button gray. retry: the command goes once more when the device answers a ping again, unless
    # a newer command came first. A short wait was not enough: on 2026-12-28 the fan's Wi-Fi dropped for over 38 s, with its
    # switch on. While the switch is off, only the pings go, and after ANSWER_WAIT the tracker stops.
    device_commands[device] += 1
    number = device_commands[device]
    result = {}
    def log(text):
        with open('logs.txt', 'a') as file:
            file.write(f'{datetime.now()}: {text}\n')
    def run():
        if second_try:
            # outside the lock, so that a newer command does not wait for this
            give_up = monotonic() + ANSWER_WAIT
            while not device_answers(device):
                if number != device_commands[device]:
                    result['overtaken'] = True
                    return
                if monotonic() >= give_up:
                    result['gave_up'] = True
                    log(f'{what}: no second try, as the {device} did not answer for {humanize.naturaldelta(ANSWER_WAIT)}')
                    return
                sleep(RETRY_MS / 1000)
        with device_locks[device]:
            if number != device_commands[device]:
                result['overtaken'] = True
                return
            try:
                command()
                if second_try:
                    log(f'{what} worked on the second try')
            except Exception as e:
                result['error'] = e
                log(f"{what} failed{' on the second try' if second_try else ''}: {e}"
                    + (f'. One more try when it answers again, for up to {humanize.naturaldelta(ANSWER_WAIT)}' if retry else ''))
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    def when_done():
        if worker.is_alive():
            root.after(200, when_done)
            return
        if result.get('overtaken') or result.get('gave_up'):
            return
        error = result.get('error')
        if error:
            no_answer.add(device)
        else:
            no_answer.discard(device)
        show_device_state(device)
        if error and alert_error:
            alert(f'MAT: {error}')
        if error and retry:
            def second():
                if number == device_commands[device]:
                    send_to_device(device, what, command, second_try=True)
            root.after(RETRY_MS, second)
    root.after(200, when_done)

def switch_fan(on):
    send_to_device('fan', f"Fan {'on' if on else 'off'}", lambda: set_fan(on), retry=True)

def switch_fan_off_at_speed(speed):
    # Sleep at night: off, and the fan keeps this speed for the next time it turns on
    send_to_device('fan', f'Fan speed {speed} and off', lambda: set_fan_speed_and_off(speed), retry=True)

def switch_light(on):
    send_to_device('light', f"Light {'on' if on else 'off'}", lambda: set_light(on), retry=True)

def toggle_device(device):
    # the FAN and LIGHT buttons: an error shows at once, and there is no second try
    send_to_device(device, f'{device.upper()} button', device_toggles[device], alert_error=True)

def choose_fan_speed(speed):
    # 0 turns the fan off; a speed from 1 to 6 also turns it on. An error shows at once, and there is no second try.
    send_to_device('fan', f'Fan speed {speed}', (lambda: set_fan_speed(speed)) if speed else (lambda: set_fan(False)), alert_error=True)

def switch_phone_dnd(on):
    # Do Not Disturb on my phone, together with the mute on this PC.
    # In a thread, as adb can need some seconds to find the phone; an error (for example, Wireless debugging is off) shows when it ends.
    errors = []
    def run():
        try:
            set_phone_dnd(on)
        except Exception as e:
            errors.append(e)
            with open('logs.txt', 'a') as file:
                file.write(f"{datetime.now()}: Phone DND {'on' if on else 'off'} failed: {e}\n")
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    def alert_when_done():
        if worker.is_alive():
            root.after(500, alert_when_done)
        elif errors:
            alert(f'MAT: {errors[0]}')
    root.after(500, alert_when_done)

def light_by_clock(was_dark=None):
    # at 6 PM (DARK_FROM) the tubelight turns on when I am in my room (Work, Meeting, or eating in my room), and at 7 AM it turns off.
    # It waits until the next of these times, but at most 10 minutes at a time, so that a PC sleep or a clock change cannot delay it for long.
    now = datetime.now()
    dark = is_dark(now)
    if was_dark is not None and dark != was_dark:
        if not dark:
            switch_light(False)
        elif in_room:
            switch_light(True)
    switch_at = at_hour(now, DARK_UNTIL if dark else DARK_FROM)
    if switch_at <= now:
        switch_at += timedelta(days=1)
    wait = min(switch_at - now, timedelta(minutes=10))
    root.after(int(wait.total_seconds() * 1000) + 1, light_by_clock, dark)   # + 1 ms: wake just after the switch time, not just before

def activity_chooser():
    global fan_speed_box
    for k,i in enumerate(activities):
        # add button
        button = Button(frame, text=i.upper(), command=lambda k=k: set_activity(k), width=20, bg='brown', fg='white')
        buttons.append(button)
    # Ctrl+click on Eat: eating in my room ('break': not also the plain click)
    eat = activities.index('Eat')
    def eat_in_my_room(event):
        set_activity(eat, in_my_room=True)
        return 'break'
    buttons[eat].bind('<Control-Button-1>', eat_in_my_room)
    
    first_n = 5
    # first four buttons in two rows
    for i in range(first_n):
        buttons[i].grid(row=i//2, column=i%2)
    #  line break
    Label(frame, text='\n').grid(row=first_n//2 + 1, column=0)
    # last 3 button in the third row
    for i in range(first_n, len(activities)):
        buttons[i].grid(row=first_n + (i-1)//2, column=(i-1) % 2)
    # line break, then fan (with its speed dropdown) and light in a new row below the activities
    row = frame.grid_size()[1]
    Label(frame, text='\n').grid(row=row, column=0)
    for column, device in enumerate(device_toggles):
        cell = Frame(frame)
        cell.grid(row=row + 1, column=column, sticky='nsew')
        device_buttons[device] = Button(cell, text=device.upper(), command=lambda d=device: toggle_device(d), fg='white')
        device_buttons[device].pack(side=LEFT, fill=BOTH, expand=True)
        show_device_state(device)
    speed = fan_speed_box = ttk.Combobox(device_buttons['fan'].master, values=list(range(7)), width=2, state='readonly')
    show_device_state('fan')
    speed.bind('<<ComboboxSelected>>', lambda event: choose_fan_speed(int(event.widget.get())))
    # a number key from 0 (off) to 6 picks that speed, as a click in the list does: on the dropdown and on its open list
    # (Tk makes that list itself, so the binding goes on its class, ComboboxListbox)
    def pick_speed_by_key(event):
        if event.char in tuple('0123456'):
            speed.tk.call('ttk::combobox::Unpost', speed)   # closes the list if it is open
            speed.focus_set()
            speed.set(event.char)
            speed.event_generate('<<ComboboxSelected>>')
            return 'break'
    speed.bind('<KeyPress>', pick_speed_by_key)
    speed.bind_class('ComboboxListbox', '<KeyPress>', pick_speed_by_key)
    speed.pack(side=LEFT, fill=Y)




root.title('Activity Tracker')
# set window size
root.geometry('300x320')
# add heading
heading = Label(root, text='Choose your activity', font=('Arial', 15))
heading.pack()
# add break
def add_break(text = '\n'):
    break_label = Label(root, text=text)
    break_label.pack()
add_break()
# add frame
frame = Frame(root)
frame.pack()
activity_chooser()
activity_label = Label(root, text='-', font=('Helvetica', 10))
activity_label.pack()
last_activity_label = Label(root, text='-', font=('Helvetica', 10))
last_activity_label.pack()
restore_last_activity()
light_by_clock()
add_break()
made_with_love_text ='Made with ❤️ by ம🥰'
try:
    with open('made.png', 'rb') as made_with_love_img:
        made_with_love = PhotoImage(data=made_with_love_img.read())
    # reduce image size by 70%
    made_with_love = made_with_love.subsample(2, 2)
    made_with_love_label = Label(root, image=made_with_love, compound=LEFT, background='black')
    made_with_love_label.pack()
except Exception as e:
    # If image fails to load, just show text
    made_with_love_label = Label(root, text=made_with_love_text, background='black', fg='white')
    made_with_love_label.pack()
    with open('logs.txt', 'a') as file:
        file.write(f'{datetime.now()}: Image loading failed: {str(e)}\n')
add_break()
add_break('-')
# button to reload app
def reload_app():
    root.destroy()
    import webbrowser
    webbrowser.open(r'C:\Users\smart\Documents\Modern-Activity-Tracker\modern_activity_tracker.pyw')
    # os.system(r'cd C:\Users\smart\Documents\Modern-Activity-Tracker && py modern_activity_tracker.pyw &')


if username == 'SmartManoj':
    reload_button = Button(root, text='Reload', command=reload_app)
    reload_button.pack()
    root.geometry('300x530')

publish_activity()

try:
    root.mainloop()
except Exception as e:
    alert(f'MAT: {str(e)}')
    with open('logs.txt', 'a') as file:
        e=traceback.format_exc()
        print(e, file=file)
