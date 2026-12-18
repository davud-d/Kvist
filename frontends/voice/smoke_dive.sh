#!/usr/bin/env bash
# Exercise real XI2 events only inside a disposable display.
set -eu
cd "$(dirname "$0")"
cargo build --quiet --release --locked --offline --manifest-path dive-daemon/Cargo.toml
xvfb-run -a bash -eu <<'INNER'
unset I3SOCK
XDG_RUNTIME_DIR=$(mktemp -d)
export XDG_RUNTIME_DIR
i3 -c /dev/null >/dev/null 2>&1 &
python3 - <<'PY'
import json
import os
import subprocess
import sys
import time
import tkinter as tk

from dive import Dive, x
from Xlib import display
from Xlib.ext import xinput


def pump(seconds):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        root.update()
        time.sleep(.008)


def masters():
    return [d.name for d in conn.xinput_query_device(xinput.AllMasterDevices).devices]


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
time.sleep(.4)
conn = display.Display()
original = masters()
root = tk.Tk()
panel = Dive(root)
pump(.2)
child = subprocess.Popen([sys.executable, "-c", target], stdout=subprocess.PIPE, text=True)
try:
    pump(.5)
    assert x("getwindowname", x("getactivewindow")) == "Dive test target"
    panel.palette.hide()
    panel.palette.show()
    pump(.2)
    assert root.winfo_width()*9 == root.winfo_height()*16
    assert root.overrideredirect()
    fake = """
import json, os, sys
def send(**event):
    print(json.dumps(event),flush=True)
def read():
    return json.loads(input())
assert os.getenv("KVIST_DIVE_MODE") == "1"
assert sys.argv[-4:] == ["--frontend","stdio-multi","--role","universal"]
send(type="hello")
send(type="manifest")
assert read()["name"] == "new"
send(type="command_result",name="new",ok=True)
assert read() == {"type":"goal","text":"привет"}
send(type="stream_chunk",text="Ответ ядра")
send(type="stream_commit",text="Ответ ядра")
send(type="turn_end")
assert read()["text"]=="Посмотри на окно"
send(type="input_request",kind="confirm",request_id="grant",title="Dive")
assert read()=={"request_id":"grant","approved":True}
send(type="input_request",kind="text",request_id="frame",purpose="dive",
     body=json.dumps({"tool":"observe","params":{"question":"What is here?"}}))
frame=json.loads(read()["value"])
assert frame["jpeg"]
send(type="input_request",kind="text",request_id="click",purpose="dive",
     body=json.dumps({"tool":"interact","params":{"window":frame["window"],"action":"click","x":250,"y":350}}))
assert json.loads(read()["value"])["sent"]
send(type="final",message="Clicked")
send(type="turn_end")
assert read()["type"]=="cancel"
"""
    os.environ["KVIST_CORE_CMD"]=json.dumps([sys.executable,"-c",fake])
    panel.entry.insert(0,"привет")
    panel.submit(None)
    assert panel.draft=="привет" and not panel.pointer and not panel.core
    panel.palette.allow.invoke()
    pump(.6)
    assert panel.palette.status_text=="Ответ ядра" and not panel.pointer
    panel.speech({"event":"text","text":"Посмотри на окно"})
    pump(.25)
    assert panel.question["kind"]=="confirm"
    panel.palette.allow.invoke()
    pump(.3)
    assert panel.question["request_id"]=="frame"
    panel.palette.allow.invoke()
    pump(.4)
    assert panel.pending[0]=="click"
    panel.confirm.invoke()
    pump(.4)
    assert panel.reply=="Clicked" and not panel.busy, panel.palette.status_text
    worker=panel.core.process
    panel.disconnect()
    assert worker.wait(timeout=3)==0
    del os.environ["KVIST_CORE_CMD"]
    panel.toggle_live()
    assert panel.requesting_live and not panel.live
    panel.clear()
    panel.allow_live()
    assert not panel.live
    panel.palette.hide()
    pump(.1)
    assert len(masters()) == len(original)+2
    assert panel.pointer.snapshot().size == (panel.bounds.w, panel.bounds.h)
    human = x("getmouselocation")
    panel.command("zoom 3")
    panel.command("click")
    pump(1.6)
    assert panel.pointer.position == panel.region.center()
    assert x("getmouselocation").split()[:2] == human.split()[:2]
    assert root.grab_status() == "global"
    x("mousemove", 20, 150, "click", 1)
    pump(.1)
    assert panel.pending and root.winfo_viewable()
    panel.execute()
    panel.command("type Hello")
    panel.execute()
    pump(.4)
    panel.command("zoom 7")
    panel.command("click")
    pump(.1)
    pill = panel.overlay.windows[-1]
    x("mousemove", pill.winfo_rootx()+133, pill.winfo_rooty()+12, "click", 1)
    pump(.2)
    assert panel.pointer is None and panel.pending is None
    assert masters() == original
finally:
    panel.close()
    child.terminate()
    output, _ = child.communicate(timeout=3)
daemon = subprocess.Popen(["./kvist-voice", "--dive-daemon"])
try:
    time.sleep(.5)
    for i in range(2):
        x("key","super+space")
        time.sleep(.2)
        window=x("search","--onlyvisible","--name","Kvist Dive")
        layer=conn.create_resource_object("window",int(window))
        assert layer.get_attributes().override_redirect
        assert layer.query_tree().parent == conn.screen().root
        x("key","Escape")
        time.sleep(.2)
        assert subprocess.run(["xdotool","search","--onlyvisible","--name","Kvist Dive"]).returncode == 1
        assert daemon.poll() is None
finally:
    daemon.terminate()
    daemon.wait(timeout=3)
assert output.splitlines().count("click") == 2 and "Hello" in output, output
print("Dive i3 smoke passed")
PY
INNER
