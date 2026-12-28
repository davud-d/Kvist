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
    assert bounds() == (320, 368, 640, 60), bounds()
    x("mousemove", 22, 170, "click", 1)
    x("key", "ctrl+comma")
    assert settled()[3] > 60
    x("key", "ctrl+comma")
    assert settled()[3] == 60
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
    x("mousemove", left + width - 36, top + 32, "click", 1)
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
    for dx in (186, 72):
        left, top, width, h = settled()
        x("key", "Return")
        x("mousemove", left + width - dx, top + h - 32, "click", 1)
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
    wait(lambda: bounds()[3] == 40, "pill")
    assert x("getmouselocation").split()[:2] == human
    layer = opened()
    send("/type World")
    time.sleep(0.4)
    x("key", "ctrl+Return")
    time.sleep(0.5)
    left, top, width, h = bounds()
    assert 132 <= width <= 440 and h == 40, (left, top, width, h)
    x("mousemove", left + width - 20, top + 20, "click", 1)
    wait(lambda: not visible() and masters() == original, "stop from pill")
    single = subprocess.Popen(["./kvist-voice", "--dive"])
    try:
        layer = wait(visible, "one-shot mode")
        assert settled() == (320, 368, 640, 60)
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
# The live session, with the real Palette under the panel and no core at all.
controller = """
import asyncio, json, os, sys
from pathlib import Path
from unittest.mock import Mock
sys.path.insert(0, os.getcwd())
from dive_palette import Palette
s = Path(os.environ["XDG_RUNTIME_DIR"])
def say(*words):
    with (s / "live-log").open("a") as log:
        print(*words, file=log)
async def main():
    loop = asyncio.get_running_loop()
    app = Mock(loop=loop, generation=1, question=None, pointer=None, busy=False, pending=None,
               requesting_live=False, draft=None, reply="", description="", live=None, window=None, mark=None)
    app.activity.rows = []
    app.on_answer = lambda ask, yes: say("answer", ask, yes)
    app.stop = lambda: say("stop")
    palette = Palette(app, lambda en, ru: en, True)
    palette.live(True)
    palette.tell(phase="listening")
    reader = asyncio.StreamReader()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    async def pump():
        while line := await reader.readline():
            palette.event(json.loads(line))
    pumping = asyncio.ensure_future(pump())
    done = 0
    while not pumping.done():
        await asyncio.sleep(0.01)
        lines = (s / "tell").read_text().splitlines() if (s / "tell").exists() else []
        for line in lines[done:]:
            palette.tell(**json.loads(line))
        done = len(lines)
asyncio.run(main())
"""
(state / "live.py").write_text(controller)


def tell(**fields):
    with (state / "tell").open("a") as commands:
        print(json.dumps(fields), file=commands)


def said():
    path = state / "live-log"
    return path.read_text().splitlines() if path.exists() else []


child = subprocess.Popen(
    [sys.executable, "-c", target], stdout=subprocess.PIPE, text=True
)
time.sleep(0.5)
daemon = subprocess.Popen(
    [
        "dive-daemon/target/release/kvist-dive",
        sys.executable,
        str(state / "live.py"),
        "--dive",
    ]
)
try:
    layer = wait(visible, "live pill")
    left, top, width, h = settled()
    assert h == 40, (left, top, width, h)
    x("mousemove", left - 40, top + 20, "click", 1)
    ask = dict(id="7", title="Send the email?", body="Mail", yes="Send", no="No")
    tell(phase="asking", ask=ask)
    left, top, width, h = settled()
    assert h > 100, h
    x("mousemove", left - 40, top + 20, "click", 1)
    time.sleep(0.3)
    x("mousemove", left + width - 40, top + h - 32, "click", 1)
    wait(lambda: said(), "answer")
    assert said() == ["answer 7 True"], said()
    # Another question takes its place: the same spot does not answer it at once.
    tell(ask={**ask, "id": "8"})
    time.sleep(0.2)
    x("click", 1)
    time.sleep(0.6)
    assert len(said()) == 1, said()
    x("click", 1)
    wait(lambda: said()[1:] == ["answer 8 True"], "second answer")
    tell(phase="listening", ask=None, note="Done.")
    assert settled()[3] > 40
    # The pointer still rests where the button was: that is not reading.
    wait(lambda: bounds()[3] == 40, "the answer folds", timeout=7)
    left, top, width, h = settled()
    x("mousemove", left + width - 20, top + 20, "click", 1)
    wait(lambda: said()[2:] == ["stop"], "stop")
finally:
    daemon.terminate()
    daemon.wait(timeout=3)
    child.terminate()
    output, _ = child.communicate(timeout=3)
assert output.splitlines().count("click") == 2, output
print("Dive native i3 smoke passed", short, wrapped, folded)
PY
INNER
