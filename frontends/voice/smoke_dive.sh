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
assert output.splitlines().count("click") == 1 and "Hello" in output, output
print("Dive i3 smoke passed")
PY
INNER
