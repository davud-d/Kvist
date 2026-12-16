# -*- coding: utf-8 -*-
"""Turn clean recordings into the site's showcase: clips, posters, result pictures, src/showcase.json.

    python3 build.py runs.json

runs.json: {"en": [{"id", "folder", "ws", "out", "root"?, "table"?, "points"?}, ...], "ru": [...]}
in the order the film plays them. Needs ffmpeg, ImageMagick, LibreOffice (soffice),
pdftoppm and the site's playwright with a system Chrome.
"""
from __future__ import annotations

import glob
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SITE = Path(__file__).resolve().parents[2]
MEDIA = SITE / "assets/showcase/media"
WEB = "/assets/showcase"
CLIP_W, CLIP_H = 1440, 900
PRE = 1.2
HOLD = 4.0
# The film is a guided tour of the run: a few key moments shown slowly enough to read, with a
# short fast-forward between them. Squeezing a whole run into a few seconds made every frame
# jump a minute of work, and nothing on screen could be followed.
BEATS = 6           # key moments per run, at most
LEAD = 0.6          # real seconds shown before the step appears
DWELL = 5.5         # real seconds shown after it
BEAT_SECONDS = 2.6  # what a key moment takes in the film
SKIP_SECONDS = 0.7  # what the fast-forward between two moments takes
ORDER = ("deck", "report", "papers", "landing")  # the film's order, the headline words' order

# The first recordings drew the X server's own small pointer where xdotool left it.
DELOGO = "delogo=x=794:y=874:w=22:h=32,"

# Where the pointer goes, as fractions of the recorded screen, per interface: the field,
# the newest line of the transcript (where a step appears), the panel of changed files.
# `text` is how the field lays out what is typed: [left x, first line y, character width,
# line height, columns]; the camera follows the caret along it.
POINTS = {
    "glass": {"input": [0.42, 0.5], "text": [0.301, 0.446, 0.00732, 0.0267, 56], "work": [0.6, 0.45], "latest": [0.36, 0.77], "answer": [0.12, 0.075]},
    "space": {"input": [0.30, 0.607], "text": [0.226, 0.581, 0.0075, 0.0272, 73], "work": [0.36, 0.5], "latest": [0.14, 0.84], "answer": [0.76, 0.446]},
}
# What makes a step a key moment, by action type; the first look at the files always is one.
WEIGHT = {"write_file": 3, "run_shell": 2, "read_multiple_files": 2, "generate_image": 3,
          "replace_in_file": 1, "read_file": 1, "list_tree": 1, "list_dir": 1}
SCRATCH = re.compile(r"/tmp/kvist-scratch-[0-9a-f]+/")


def ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], check=True)


def events(ws: Path) -> list[dict]:
    path = sorted(glob.glob(str(ws / ".kvist/sessions/*.events.jsonl")))[-1]
    return [json.loads(line) for line in open(path, encoding="utf-8")]


def key_moments(evs: list[dict], tl: dict, ws: Path) -> list[dict]:
    """The run's own steps worth stopping at: time on the recording, kind and its own words."""
    steps = []
    for record in evs:
        event = record["event"]
        if event["type"] != "step" or event.get("action_type") == "final_answer":
            continue
        label = short(SCRATCH.sub("", str(event.get("action_description") or "")).replace(f"{ws}/", ""))
        t = record["ts"] - tl["t0_wall"]
        # KVIST.md is Kvist's own notes about the folder, not the person's work; a look at "."
        # names nothing a viewer can read.
        telling = label and "KVIST.md" not in label and not label.endswith(" .")
        if telling and tl["enter"] < t < tl["done"] and WEIGHT.get(event["action_type"]):
            steps.append({"t": t, "type": event["action_type"], "label": label})
    if not steps:
        return []
    work = tl["done"] - tl["enter"]
    # Spread the moments over a long run; a short one has few steps, close together, and each
    # of them counts (the papers sorted and the table written seconds apart).
    gap = work / (BEATS + 1) * 0.6 if work > 300 else 2.0
    chosen = [steps[0]]
    for step in sorted(steps[1:], key=lambda s: -WEIGHT[s["type"]]):
        if len(chosen) == BEATS:
            break
        if all(abs(step["t"] - c["t"]) >= gap for c in chosen):
            chosen.append(step)
    return sorted(chosen, key=lambda s: s["t"])


def short(label: str) -> str:
    """A step's own description, one line: a list of files keeps its first and a count."""
    head, sep, rest = label.partition(", ")
    if sep:
        label = f"{head} +{rest.count(', ') + 1}"
    return label if len(label) <= 64 else label[:63] + "…"


def tour(tl: dict, moments: list[dict]) -> tuple[list[tuple[float, float, float]], list[dict], list[list[float]]]:
    """Work segments (start, end, speed) of the recording: each moment slowly, fast-forward between.

    Returns the segments, the moments with their time in the film, and the clock map
    [film start, film end, run start, run end] per segment, so the film can show the real time.
    """
    parts, beats, clock = [], [], []
    cursor = tl["enter"]
    film = 0.0

    def add(a: float, b: float, seconds: float) -> None:
        nonlocal film
        parts.append((a, b, (b - a) / seconds))
        clock.append([round(film, 3), round(film + seconds, 3), round(a - tl["enter"], 2), round(b - tl["enter"], 2)])
        film += seconds

    for moment in moments:
        start = max(cursor, moment["t"] - LEAD)
        end = min(tl["done"], moment["t"] + DWELL)
        if end - start < 1.0:
            continue
        if start - cursor > 1.0:
            add(cursor, start, SKIP_SECONDS)
        beats.append({"at": round(film + (moment["t"] - start) / ((end - start) / BEAT_SECONDS), 2),
                      "t": round(moment["t"] - tl["enter"], 1), "kind": moment["type"], "label": moment["label"]})
        add(start, end, BEAT_SECONDS)
        cursor = end
    if tl["done"] - cursor > 0.2:
        add(cursor, tl["done"], SKIP_SECONDS)
    return parts, beats, clock


def segments(tl: dict, work: list[tuple[float, float, float]], hold: float, typing: dict | None) -> tuple[str, dict]:
    """ffmpeg filter for pre-roll, typing, the work segments and a hold; where each phase starts.

    Input 0 is the run's recording. With a retaken typing (retype.py) as input 1, the pre-roll
    and the typing come from it and the run's own recording takes over at Enter.
    """
    keys, src = (typing, 1) if typing else (tl, 0)
    t0 = max(0.0, keys["type_start"] - PRE)
    parts = [
        (src, t0, keys["type_start"], 1.0),
        (src, keys["type_start"], keys["enter"], 1.0),  # typed at a person's pace, and shown as typed
        *[(0, a, b, speed) for a, b, speed in work],
        (0, tl["done"], min(tl["end"], tl["done"] + hold), 1.0),
    ]
    chains, labels = [], []
    cover = "" if tl.get("pointer_hidden") else DELOGO
    for i, (n, a, b, speed) in enumerate(parts):
        chains.append(f"[{n}:v]trim={a:.3f}:{b:.3f},setpts=(PTS-STARTPTS)/{speed:.5f},{cover}scale={CLIP_W}:{CLIP_H}:flags=lanczos,fps=30[p{i}]")
        labels.append(f"[p{i}]")
    graph = ";".join(chains) + f";{''.join(labels)}concat=n={len(parts)}:v=1:a=0[v]"
    type_at = keys["type_start"] - t0
    enter_at = type_at + (keys["enter"] - keys["type_start"])
    done_at = enter_at + sum((b - a) / speed for a, b, speed in work)
    duration = done_at + (parts[-1][2] - parts[-1][1])
    return graph, {"typeAt": round(type_at, 2), "enterAt": round(enter_at, 2), "doneAt": round(done_at, 2), "duration": round(duration, 2)}


def encode(sources: list[Path], graph: str, out: Path, crf: int) -> None:
    """The clip twice: VP9 in WebM, which every Firefox plays (Waterfox has no H.264 at all and
    froze the film on its first frame), and H.264 in MP4 for Safari and older phones."""
    webm = out.with_suffix(".webm")
    if webm.is_file() and all(webm.stat().st_mtime > source.stat().st_mtime for source in sources):
        return  # already cut from these recordings; encoding is the slow part
    inputs = [arg for source in sources for arg in ("-i", str(source))]
    ff(*inputs, "-filter_complex", graph, "-map", "[v]", "-c:v", "libx264", "-preset", "slow",
       "-crf", str(crf), "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", str(out))
    ff("-i", str(out), "-c:v", "libvpx-vp9", "-crf", str(crf + 14), "-b:v", "0", "-row-mt", "1",
       "-cpu-used", "4", "-deadline", "good", "-an", str(webm))


def webp(src: Path, dst: Path, width: int, quality: int = 82, trim: bool = False) -> dict:
    # A spreadsheet prints onto a page with wide margins; the picture is the cells.
    crop = ["-trim", "+repage", "-bordercolor", "white", "-border", "36"] if trim else []
    subprocess.run(["magick", str(src), *crop, "-resize", f"{width}x>", "-quality", str(quality), str(dst)], check=True)
    w, h = subprocess.run(["magick", "identify", "-format", "%w %h", str(dst)], capture_output=True, text=True, check=True).stdout.split()
    return {"src": f"{WEB}/{dst.name}", "w": int(w), "h": int(h)}


def office_pages(doc: Path, tmp: Path) -> list[Path]:
    subprocess.run(["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(tmp), str(doc)],
                   check=True, capture_output=True, env={"HOME": str(tmp), "PATH": "/usr/bin:/bin"})
    pdf = tmp / (doc.stem + ".pdf")
    subprocess.run(["pdftoppm", "-r", "110", "-png", str(pdf), str(tmp / "page")], check=True)
    return sorted(tmp.glob("page-*.png"))


def newest(ws: Path, pattern: str) -> Path:
    found = [p for p in ws.rglob(pattern) if ".venv" not in p.parts and ".kvist" not in p.parts]
    return max(found, key=lambda p: p.stat().st_mtime)


def result_slides(ws: Path, key: str, tmp: Path) -> dict:
    deck = newest(ws, "*.pptx")
    pages = office_pages(deck, tmp)
    images = [webp(page, MEDIA / f"{key}-slide-{i + 1}.webp", 1600) for i, page in enumerate(pages[:8])]
    return {"kind": "slides", "file": deck.name, "images": images}


def result_sheet(ws: Path, key: str, tmp: Path) -> dict:
    book = newest(ws, "*.xlsx")
    names = subprocess.run([str(ws / ".venv/bin/python"), "-c",
                            "import openpyxl,sys,json;print(json.dumps(openpyxl.load_workbook(sys.argv[1]).sheetnames))", str(book)],
                           capture_output=True, text=True, check=True).stdout
    sheets = json.loads(names)
    pages = office_pages(book, tmp)
    images = [webp(page, MEDIA / f"{key}-sheet-{i + 1}.webp", 1600, trim=True) for i, page in enumerate(pages[:len(sheets)])]
    return {"kind": "sheet", "file": book.name, "images": images, "tabs": sheets[:len(images)]}


TABLE_ROW = re.compile(r"^\s*\|(.+)\|\s*$")


def result_papers(ws: Path, folder_root: str, table: str) -> dict:
    table_md = ws / table
    rows = []
    for line in table_md.read_text(encoding="utf-8").splitlines():
        m = TABLE_ROW.match(line)
        if m and not set(m.group(1)) <= set("-:| "):
            rows.append([re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", c.strip()).replace("**", "") for c in m.group(1).split("|")])
    head, body = rows[0], rows[1:]
    # A column of file paths is for the person's folder, not for a preview of the table.
    keep = [i for i, name in enumerate(head) if not re.search(r"file|файл|link|ссылк|path|путь", name, re.I)]
    head = [head[i] for i in keep]
    body = [[row[i] for i in keep if i < len(row)] for row in body]
    late = [i for i, row in enumerate(body) if any(re.search(r"overdue|просроч|прошёл|прошел", c, re.I) for c in row)]
    root = ws / folder_root
    folders = []
    # The sorted papers may sit right in the workspace: its .venv and .kvist are not among them.
    hidden = lambda p: any(part.startswith(".") for part in p.relative_to(root).parts)  # noqa: E731
    for sub in sorted(p for p in root.rglob("*") if p.is_dir() and not hidden(p)):
        files = sorted(f.name for f in sub.iterdir() if f.is_file())
        if files:
            folders.append({"name": str(sub.relative_to(root)), "files": files})
    return {"kind": "papers", "file": str(table_md.relative_to(ws)), "folders": folders,
            "table": {"title": table_md.name, "head": head, "rows": body, "overdue": late}}


def result_site(ws: Path, key: str, tmp: Path) -> dict:
    page = newest(ws, "index.html")
    script = tmp / "shot.mjs"
    script.write_text(f"""
import {{ chromium }} from "{SITE}/node_modules/playwright/index.mjs";
const b = await chromium.launch({{ executablePath: "/usr/bin/google-chrome-stable" }});
for (const [name, vp, mobile] of [["desk", {{width: 1440, height: 900}}, false], ["phone", {{width: 390, height: 844}}, true]]) {{
  const p = await b.newPage({{ viewport: vp, deviceScaleFactor: mobile ? 2 : 1, isMobile: mobile, reducedMotion: "reduce" }});
  await p.goto("file://{page}", {{ waitUntil: "networkidle" }});
  // Sections that fade in as they scroll into view stay blank in a full-page shot taken
  // from the top: scroll down through the page first, as a reader would, then back up.
  await p.evaluate(async () => {{
    for (let y = 0; y < document.body.scrollHeight; y += 300) {{
      window.scrollTo(0, y);
      await new Promise((r) => setTimeout(r, 120));
    }}
    window.scrollTo(0, 0);
  }});
  await p.waitForTimeout(1200);
  await p.screenshot({{ path: "{tmp}/" + name + ".png", fullPage: true }});
}}
await b.close();
""")
    subprocess.run(["node", str(script)], check=True)
    desk = tmp / "desk.png"
    subprocess.run(["magick", str(desk), "-crop", "1440x3200+0+0", "+repage", str(desk)], check=True)
    phone = tmp / "phone.png"
    subprocess.run(["magick", str(phone), "-crop", "780x1650+0+0", "+repage", str(phone)], check=True)
    return {"kind": "site", "file": page.name, "url": page.name,
            "desktop": webp(desk, MEDIA / f"{key}-desktop.webp", 1200, 78),
            "mobile": webp(phone, MEDIA / f"{key}-phone.webp", 420, 80)}


def build(lang: str, run: dict) -> dict:
    ws, out = Path(run["ws"]).resolve(), Path(run["out"]).resolve()
    tl = json.loads((out / "timeline.json").read_text())
    key = f"{lang}-{run['id']}"
    sources = [out / "raw.mp4"]
    typing = None
    if (out / "typing.json").is_file():
        typing = json.loads((out / "typing.json").read_text())
        sources.append(out / "typing.mp4")
    evs = events(ws)
    parts, beats, clock = tour(tl, key_moments(evs, tl, ws))
    graph, timing = segments(tl, parts, HOLD, typing)
    encode(sources, graph, MEDIA / f"{key}.mp4", 30)
    work = tl["done"] - tl["enter"]
    full_graph, _ = segments(tl, [(tl["enter"], tl["done"], work / max(12.0, min(40.0, work / 6)))], 7.0, typing)
    encode(sources, full_graph, MEDIA / f"{key}-full.mp4", 28)
    poster = MEDIA / f"{key}.jpg"
    first = typing or tl
    ff("-ss", f"{max(0.0, first['type_start'] - PRE) + 0.3:.2f}", "-i", str(sources[-1]), "-frames:v", "1",
       "-vf", f"scale={CLIP_W}:{CLIP_H}", "-q:v", "5", str(poster))
    usage = [e["event"] for e in evs if e["event"]["type"] == "usage" and e["event"].get("kind") == "turn"]
    cost = sum(u.get("cost_usd", 0) for u in usage)
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        kind = run["id"]
        if kind == "deck":
            result = result_slides(ws, key, tmp)
        elif kind == "report":
            result = result_sheet(ws, key, tmp)
        elif kind == "papers":
            result = result_papers(ws, run["root"], run["table"])
        else:
            result = result_site(ws, key, tmp)
    points = POINTS[tl["frontend"]] | run.get("points", {})
    return {
        # The request as the run received it, which is what the copy button must give.
        "id": run["id"], "folder": run["folder"],
        "prompt": next(e["event"]["text"] for e in evs if e["event"]["type"] == "user"),
        "model": "DeepSeek V4.1 Flash", "effort": "max",
        "ui": "Kvist Glass" if tl["frontend"] == "glass" else "Kvist Space",
        "seconds": round(tl["done"] - tl["enter"], 1),
        "cost": f"${cost:.3f}" if cost else None,
        "clip": {"src": f"{WEB}/{key}.mp4", "webm": f"{WEB}/{key}.webm", "poster": f"{WEB}/{key}.jpg", "w": CLIP_W, "h": CLIP_H, **timing, **points,
                 "beats": [{**beat, "at": round(timing["enterAt"] + beat["at"], 2)} for beat in beats],
                 "clock": [[round(timing["enterAt"] + a, 2), round(timing["enterAt"] + b, 2), r0, r1] for a, b, r0, r1 in clock]},
        "full": {"src": f"{WEB}/{key}-full.mp4", "webm": f"{WEB}/{key}-full.webm"},
        "result": result,
    }


def main() -> int:
    runs = json.loads(Path(sys.argv[1]).read_text())
    MEDIA.mkdir(parents=True, exist_ok=True)
    target = SITE / "src/showcase.json"
    data = json.loads(target.read_text()) if target.exists() else {}
    for lang, items in runs.items():
        # A run listed here replaces the one with its id; the others stay as they were built.
        scenes = {scene["id"]: scene for scene in data.get(lang, [])}
        for run in items:
            scenes[run["id"]] = build(lang, run)
        data[lang] = [scenes[key] for key in ORDER if key in scenes]
        print(lang, [(s["id"], s["seconds"], s["cost"]) for s in data[lang]])
    target.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
