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
WORK_SECONDS = 7.0  # the run, squeezed, in the film
TYPE_SECONDS = 3.5  # the typing, whatever it took live
PRE = 1.2
HOLD = 4.0
ORDER = ("deck", "report", "papers", "landing")  # the film's order, the headline words' order

# The first recordings drew the X server's own small pointer where xdotool left it.
DELOGO = "delogo=x=794:y=874:w=22:h=32,"

# Where the pointer goes, as fractions of the recorded screen, per interface.
POINTS = {
    "glass": {"input": [0.42, 0.5], "work": [0.6, 0.45], "answer": [0.12, 0.075]},
    "space": {"input": [0.30, 0.607], "work": [0.36, 0.5], "answer": [0.76, 0.446]},
}


def ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], check=True)


def events(ws: Path) -> list[dict]:
    path = sorted(glob.glob(str(ws / ".kvist/sessions/*.events.jsonl")))[-1]
    return [json.loads(line) for line in open(path, encoding="utf-8")]


def segments(tl: dict, work_seconds: float, hold: float) -> tuple[str, dict]:
    """ffmpeg filter for pre-roll, typing, work and hold; and where each phase starts in the result."""
    t0 = max(0.0, tl["type_start"] - PRE)
    typing = tl["enter"] - tl["type_start"]
    work = tl["done"] - tl["enter"]
    type_speed = max(1.5, typing / TYPE_SECONDS)
    parts = [
        (t0, tl["type_start"], 1.0),
        (tl["type_start"], tl["enter"], type_speed),
        (tl["enter"], tl["done"], work / work_seconds),
        (tl["done"], min(tl["end"], tl["done"] + hold), 1.0),
    ]
    chains, labels = [], []
    cover = "" if tl.get("pointer_hidden") else DELOGO
    for i, (a, b, speed) in enumerate(parts):
        chains.append(f"[0:v]trim={a:.3f}:{b:.3f},setpts=(PTS-STARTPTS)/{speed:.5f},{cover}scale={CLIP_W}:{CLIP_H}:flags=lanczos,fps=30[p{i}]")
        labels.append(f"[p{i}]")
    graph = ";".join(chains) + f";{''.join(labels)}concat=n={len(parts)}:v=1:a=0[v]"
    type_at = tl["type_start"] - t0
    enter_at = type_at + typing / type_speed
    done_at = enter_at + work_seconds
    duration = done_at + (parts[3][1] - parts[3][0])
    return graph, {"typeAt": round(type_at, 2), "enterAt": round(enter_at, 2), "doneAt": round(done_at, 2), "duration": round(duration, 2)}


def encode(raw: Path, graph: str, out: Path, crf: int) -> None:
    if out.is_file() and out.stat().st_mtime > raw.stat().st_mtime:
        return  # already cut from this recording; encoding is the slow part
    ff("-i", str(raw), "-filter_complex", graph, "-map", "[v]", "-c:v", "libx264", "-preset", "slow",
       "-crf", str(crf), "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", str(out))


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
    for sub in sorted(p for p in root.rglob("*") if p.is_dir()):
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
  const p = await b.newPage({{ viewport: vp, deviceScaleFactor: mobile ? 2 : 1, isMobile: mobile }});
  await p.goto("file://{page}", {{ waitUntil: "networkidle" }});
  await p.waitForTimeout(800);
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
    raw = out / "raw.mp4"
    graph, timing = segments(tl, WORK_SECONDS, HOLD)
    encode(raw, graph, MEDIA / f"{key}.mp4", 30)
    work = tl["done"] - tl["enter"]
    full_graph, _ = segments(tl, max(12.0, min(40.0, work / 6)), 7.0)
    encode(raw, full_graph, MEDIA / f"{key}-full.mp4", 28)
    poster = MEDIA / f"{key}.jpg"
    ff("-ss", f"{max(0.0, tl['type_start'] - PRE) + 0.3:.2f}", "-i", str(raw), "-frames:v", "1",
       "-vf", f"scale={CLIP_W}:{CLIP_H}", "-q:v", "5", str(poster))
    evs = events(ws)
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
        "clip": {"src": f"{WEB}/{key}.mp4", "poster": f"{WEB}/{key}.jpg", "w": CLIP_W, "h": CLIP_H, **timing, **points},
        "full": {"src": f"{WEB}/{key}-full.mp4"},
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
