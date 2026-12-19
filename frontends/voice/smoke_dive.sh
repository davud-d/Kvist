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
    assert root.winfo_height()==60
    assert root.overrideredirect()
    x("type","text")
    pump(.12)
    assert panel.entry.get("1.0","end-1c")=="text"
    x("mousemove", root.winfo_rootx()+23,root.winfo_rooty()+28, "click",1)
    pump(.1)
    assert panel.entry.index("insert")=="1.0",panel.entry.index("insert")
    panel.entry.delete("1.0","end")
    panel.palette.sheet.event_generate("<Button-3>", x=28, y=30)
    pump(.2)
    assert panel.palette.bar.winfo_viewable()
    panel.palette.sheet.event_generate("<Button-3>", x=28, y=30)
    pump(.2)
    assert root.winfo_height()==60
    panel.entry.insert("1.0","Long message " * 90)
    pump(.25)
    assert panel.palette.header==60+panel.palette.line*5
    assert panel.entry.yview()[0]>0
    panel.entry.delete("1.0","end")
    pump(.2)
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
goal=read()
if goal.get("text")=="Cancel me":
    send(type="stream_chunk",text="Running")
    assert read()["type"]=="cancel"
    sys.exit(0)
assert goal == {"type":"goal","text":"Открой Spotify"}
send(type="reasoning_start")
send(type="reasoning_chunk",text="Проверю, запущено ли приложение.")
send(type="reasoning_commit", duration_seconds=1.2)
send(type="step",step=1,action_description="Открыть Spotify")
send(type="action_result",step=1,ok=True)
send(type="stream_chunk",text="Spotify ")
send(type="stream_chunk",text="открыт.",append=True)
assert read()=={"type":"continue_test"}
send(type="stream_commit",text="Spotify открыт.")
send(type="turn_end")
assert read()["text"]=="Посмотри на окно"
send(type="input_request",kind="confirm",request_id="grant",title="Dive")
assert read()=={"request_id":"grant","approved":True}
send(type="input_request",kind="text",request_id="target",purpose="dive",
     body=json.dumps({"tool":"target","params":{}}))
target=json.loads(read()["value"])
send(type="input_request",kind="text",request_id="frame",purpose="dive",
     body=json.dumps({"tool":"observe","params":{"target":target,"window":target["window"],"question":"What is here?"}}))
frame=json.loads(read()["value"])
assert frame["jpeg"]
send(type="input_request",kind="text",request_id="click",purpose="dive",
     body=json.dumps({"tool":"interact","params":{"target":target,"window":frame["window"],"action":"click","x":250,"y":350}}))
assert json.loads(read()["value"])["sent"]
send(type="final",message="Clicked")
send(type="turn_end")
assert read()["type"]=="cancel"
"""
    os.environ["KVIST_CORE_CMD"]=json.dumps([sys.executable,"-c",fake])
    panel.palette.resident=True
    panel.entry.insert("1.0","Cancel me")
    panel.submit(None)
    for _ in range(100):
        pump(.02)
        if panel.reply=="Running":
            break
    assert panel.busy and panel.reply=="Running"
    old=panel.core.process
    panel.palette.sheet.event_generate("<Button-1>", x=root.winfo_width()-30,y=30)
    pump(.2)
    assert old.wait(timeout=3)==0 and not panel.core and not root.winfo_viewable()
    panel.palette.resident=False
    panel.palette.show()
    panel.entry.insert("1.0","Открой Spotify")
    panel.submit(None)
    assert panel.draft=="Открой Spotify" and not panel.pointer and panel.core
    for _ in range(100):
        pump(.02)
        if panel.reply=="Spotify открыт.":
            break
    pump(.2)
    assert panel.reply=="Spotify открыт." and panel.busy
    assert root.winfo_height()>120
    box=panel.palette.content
    visible=[box.itemcget(i,"text") for i in box.find_withtag("content")]
    assert panel.palette.tail[0]=="Проверю, запущено ли приложение."
    assert panel.entry.get("1.0","end-1c")==""
    assert "✓   Открыть Spotify" in visible and visible[-1]=="Spotify открыт."
    panel.on_core(dict(type="reasoning_start"))
    panel.on_core(dict(type="reasoning_chunk",text="A very long sentence about the open window. "*45))
    pump(.2)
    assert panel.palette.thought_base < 0
    assert panel.palette.thought.winfo_height()==6*panel.palette.thought_line
    stable=panel.palette.content.winfo_rooty()
    panel.on_core(dict(type="reasoning_chunk",text=" Last word."*30,append=True))
    pump(.2)
    assert panel.palette.content.winfo_rooty()==stable
    panel.core.send(type="continue_test")
    pump(.25)
    assert panel.palette.status_text=="Spotify открыт." and not panel.pointer
    panel.message("line\n"*60)
    pump(.25)
    assert panel.palette.overflow>0 and root.winfo_height()<root.winfo_screenheight()
    panel.palette.wheel(56)
    assert panel.palette.scroll==56
    panel.speech({"event":"text","text":"Посмотри на окно"})
    pump(.25)
    assert panel.question["kind"]=="confirm"
    panel.palette.allow.invoke()
    pump(1.7)
    assert panel.reply=="Clicked" and not panel.busy, panel.palette.status_text
    worker=panel.core.process
    assert panel.pointer
    subprocess.run(["i3-msg","workspace","9"],check=True)
    pump(.4)
    assert panel.pointer is None and panel.observed is None and not panel.live
    assert panel.core.process is worker and panel.reply=="Clicked"
    assert root.winfo_viewable() and root.grab_status()=="global"
    subprocess.run(["i3-msg","workspace","1"],check=True)
    pump(.4)
    panel.pin()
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
    panel.palette.hide()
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
        for desktop in ("2","9"):
            subprocess.run(["i3-msg","workspace",desktop],check=True)
            time.sleep(.35)
            assert x("search","--onlyvisible","--name","Kvist Dive")==window
            assert any(d["focused"] and d["name"]==desktop for d in json.loads(subprocess.check_output(["i3-msg","-t","get_workspaces"])))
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
