#!/usr/bin/env bash
# Real popup, keyboard grab, clipboard, XI2 events and i3, disposable display only.
set -eu
cd "$(dirname "$0")"
cargo build --quiet --release --locked --offline --manifest-path dive-daemon/Cargo.toml
xvfb-run -a -s "-screen 0 1280x800x24 +extension Composite" bash -eu <<'INNER'
unset I3SOCK SWAYSOCK WAYLAND_DISPLAY SESSION_MANAGER DBUS_SESSION_BUS_ADDRESS
XDG_RUNTIME_DIR=$(mktemp -d)
export XDG_RUNTIME_DIR GDK_SCALE=1 GDK_DPI_SCALE=1 NO_AT_BRIDGE=1 LANG=C.UTF-8
i3 -c /dev/null >/dev/null 2>&1 &
sleep .4
if command -v picom >/dev/null; then
    picom --config /dev/null --backend xrender --no-vsync >/dev/null 2>&1 &
    compositor=$!
    sleep .3
    kill -0 "$compositor"
fi
python3 - <<'PY'
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from dive import x
from Xlib import display
from Xlib.ext import shape, xinput

conn = display.Display()
root = conn.screen().root
state = Path(os.environ["XDG_RUNTIME_DIR"])


def masters():
    return [d.name for d in conn.xinput_query_device(xinput.AllMasterDevices).devices]


def wait(check, reason, timeout=4):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        assert daemon.poll() is None, daemon.returncode
        result = check()
        if result:
            return result
        time.sleep(0.025)
    raise AssertionError(
        (reason, (state / "trace").read_text() if (state / "trace").exists() else "")
    )


def visible():
    data = subprocess.run(
        ["xdotool", "search", "--onlyvisible", "--name", "^Kvist Dive$"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    if data:
        return conn.create_resource_object("window", int(data))


def bounds(kind=shape.SK.Input):
    region = layer.shape_get_rectangles(kind).rectangles
    if not region:
        return (0, 0, 0, 0)
    pos = root.translate_coords(layer, 0, 0)
    left, top = min(r.x for r in region), min(r.y for r in region)
    right, bottom = (
        max(r.x + r.width for r in region),
        max(r.y + r.height for r in region),
    )
    return (pos.x + left, pos.y + top, right - left, bottom - top)


def settled():
    time.sleep(0.36)
    box = bounds()
    assert bounds(shape.SK.Bounding) == box, (bounds(shape.SK.Bounding), box)
    return box


def opened():
    x("key", "super+space")
    layer = wait(visible, "show palette")
    time.sleep(0.34)
    assert layer.get_attributes().override_redirect
    assert layer.query_tree().parent == root
    return layer


def send(text):
    x("type", "--delay", "1", "--", text)
    x("key", "Return")


def step(name):
    wait(lambda: (state / name).exists(), name)


def proceed(name):
    (state / name).touch()


target = """
import tkinter as tk
root = tk.Tk()
root.title("Dive test target")
entry = tk.Entry(root)
entry.pack(fill="both", expand=True)
entry.bind("<Button-1>", lambda _: print("click", flush=True))
entry.bind("<KeyRelease>", lambda _: print(entry.get(), flush=True))
root.mainloop()
"""
fake = """
import json, os, sys, time
from pathlib import Path
s=Path(os.environ["XDG_RUNTIME_DIR"])
def send(**event):
    print(json.dumps(event),flush=True)
def read():
    data=json.loads(input())
    with (s/"trace").open("a") as log:
        print({k:v for k,v in data.items() if k!="value"},file=log)
    return data
def pause(name):
    (s/name).touch()
    while not (s/("go-"+name)).exists():
        time.sleep(.01)
def request(tool,**params):
    send(type="input_request",kind="text",request_id=tool,purpose="dive",
         body=json.dumps({"tool":tool,"params":params}))
    return json.loads(read()["value"])
assert os.environ["KVIST_DIVE_MODE"]=="1"
assert sys.argv[-4:]==["--frontend","stdio-multi","--role","universal"]
send(type="manifest")
assert read()["name"]=="new"
send(type="command_result",name="new",ok=True)
goal=read()
if goal.get("text")=="Cancel me":
    send(type="stream_chunk",text="Running")
    (s/"started").touch()
    assert read()["type"]=="cancel"
    (s/"cancelled").touch()
    sys.exit(0)
assert goal=={"type":"goal","text":"First line\\nSecond line"}
send(type="reasoning_start",stream_id="r")
send(type="reasoning_chunk",stream_id="r",text="One short line.")
pause("short")
send(type="reasoning_chunk",stream_id="r",text="A sentence that wraps. "*60)
pause("wrapped")
send(type="reasoning_chunk",stream_id="r",text=" Even more."*40,append=True)
pause("rolled")
send(type="reasoning_commit",stream_id="r",duration_seconds=1.2)
for i in range(2):
    tool={"kind":"read","name":{"en":"Read file","ru":"Чтение файла"},"target":"window.py","input":{}}
    send(type="call_begin",call_id=str(i),tool=tool)
    send(type="step",call_id=str(i),step=i,tool=tool)
    send(type="action_result",call_id=str(i),ok=True)
send(type="stream_chunk",text="Ready")
pause("folded")
send(type="stream_commit",text="Ready.")
send(type="turn_end")
assert read()["text"]=="Next"
send(type="input_request",kind="confirm",request_id="first",title="Allow?",body="Read window")
assert read()=={"request_id":"first","approved":False}
send(type="input_request",kind="confirm",request_id="second",title="Allow?",body="Read window")
assert read()=={"request_id":"second","approved":True}
target=request("target")
for params in [dict(action="click",x=250,y=350),dict(action="paste",text="Hello")]:
    frame=request("observe",target=target,window=target["window"],question="What is here?")
    assert frame["jpeg"]
    result=request("interact",target=target,window=frame["window"],**params)
    assert result["sent"]
    time.sleep(.2)
send(type="final",message="Clicked")
send(type="turn_end")
(s/"finish").touch()
assert read()["type"]=="cancel"
(s/"ended").touch()
"""
os.environ["KVIST_CORE_CMD"] = json.dumps([sys.executable, "-c", fake])
original = masters()
child = subprocess.Popen(
    [sys.executable, "-c", target], stdout=subprocess.PIPE, text=True
)
daemon = subprocess.Popen(["./kvist-voice", "--dive-daemon"])
try:
    time.sleep(0.7)
    assert x("getwindowname", x("getactivewindow")) == "Dive test target"
    layer = opened()
    assert bounds() == (320, 368, 640, 64), bounds()
    x("mousemove", 22, 170, "click", 1)
    x("key", "ctrl+comma")
    assert settled()[3] > 64
    x("key", "ctrl+comma")
    assert settled()[3] == 64
    x("type", "--delay", 0, "word " * 150)
    long = settled()
    assert 165 < long[3] < 230, long
    x("type", "--delay", 0, "word " * 30)
    assert settled() == long
    x("mousemove", 420, 420, "click", 4, "click", 4)
    assert bounds() == long
    x("key", "ctrl+Home", "ctrl+End", "ctrl+a")
    send("Cancel me")
    step("started")
    left, top, width, h = settled()
    x("mousemove", left + width - 30, top + 28, "click", 1)
    step("cancelled")
    wait(lambda: not visible(), "dismissed")
    layer = opened()
    x("type", "First line")
    x("type", "q")
    x("key", "ctrl+z", "ctrl+shift+z", "ctrl+z")
    x("key", "shift+Return")
    send("Second line")
    step("short")
    short = settled()
    assert 80 <= short[3] <= 113, short
    proceed("go-short")
    step("wrapped")
    wrapped = settled()
    assert 180 < wrapped[3] < 225, wrapped
    proceed("go-wrapped")
    step("rolled")
    assert settled() == wrapped
    x("type", "--delay", "1", "must not enter the next prompt")
    proceed("go-rolled")
    step("folded")
    folded = settled()
    assert folded[3] < 155, folded
    proceed("go-folded")
    time.sleep(0.4)
    x("key", "ctrl+z")
    send("Next")
    for dx in (223, 90):
        left, top, width, h = settled()
        x("key", "Return")
        x("mousemove", left + width - dx, top + h - 38, "click", 1)
    step("finish")
    assert len(masters()) == len(original) + 2
    for desktop in ("2", "9", "1"):
        subprocess.run(
            ["i3-msg", "workspace", desktop], check=True, stdout=subprocess.DEVNULL
        )
        time.sleep(0.4)
        assert visible() == layer
        assert any(
            d["focused"] and d["name"] == desktop
            for d in json.loads(
                subprocess.check_output(["i3-msg", "-t", "get_workspaces"])
            )
        )
        assert masters() == original
    x("key", "Escape")
    step("ended")
    wait(lambda: not visible(), "dismissed")
    layer = opened()
    send("/grid")
    assert settled()[3] > 280
    x("mousemove", 602, 475, "click", 1)
    time.sleep(0.6)
    human = x("getmouselocation").split()[:2]
    x("key", "ctrl+Return")
    wait(lambda: bounds()[2] == 226, "pill")
    assert x("getmouselocation").split()[:2] == human
    layer = opened()
    send("/type World")
    time.sleep(0.4)
    x("key", "ctrl+Return")
    time.sleep(0.5)
    left, top, width, h = bounds()
    assert width == 226, (left, top, width, h)
    x("mousemove", left + width - 24, top + 23, "click", 1)
    wait(lambda: not visible() and masters() == original, "stop from pill")
    single = subprocess.Popen(["./kvist-voice", "--dive"])
    try:
        layer = wait(visible, "one-shot mode")
        assert settled() == (320, 368, 640, 64)
        x("key", "Escape")
        assert single.wait(timeout=3) == 0
    finally:
        if single.poll() is None:
            single.terminate()
            single.wait(timeout=3)
finally:
    daemon.terminate()
    daemon.wait(timeout=3)
    child.terminate()
    output, _ = child.communicate(timeout=3)
assert (
    output.splitlines().count("click") == 2 and "Hello" in output and "World" in output
), output
print("Dive native i3 smoke passed", short, wrapped, folded)
PY
INNER
