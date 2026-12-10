# Checking a render

You wrote the timeline, so you know what should happen; the viewer sees it once, at full
speed, often on a phone, often muted. The check is how you see the film as they will: as
a harsh editor, not a proud author. Run it after every render that changes timing,
layout or sound, before you show anything or say it is done.

## 1. Measure: check.py

Copy this into `video/tools/check.py` and run it from the workspace root with
`"heavy": true`: `python3 video/tools/check.py video/out/film_v1.mp4 --expect 1080x1920@30 --lufs -14`
(add `--cuts 2.4,5.1,…` with the planned cut times; without them it detects cuts).
It writes `video/checks/<name>/sheet.jpg`, `phone.jpg` and `cuts.jpg` and prints a report.
It also works on sources and reference films: their cuts and shot lengths are the
grammar to match.

```python
"""Measure a rendered video and draw the sheets a reviewer looks at. Standard library only.

python3 video/tools/check.py OUT.mp4 [--cuts 2.4,6.1] [--lufs -14] [--expect 1080x1920@30] [--frames 12]
Writes video/checks/<name>/{sheet,cuts,phone}.jpg and prints a report; WARN lines are the problems found.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

FONT_GUESSES = [
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/noto/NotoSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]


def run(args):
    return subprocess.run(args, capture_output=True, text=True, errors="replace")


def ffmpeg(*args):
    return run(["ffmpeg", "-hide_banner", "-nostdin", "-y", *args])


def label_font():
    for path in FONT_GUESSES:
        if Path(path).is_file():
            return path
    listed = run(["fc-list", ":style=Bold", "file"]).stdout.split(":")[0].strip()
    return listed if listed and Path(listed).is_file() else ""


def probe(path):
    out = run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)])
    if out.returncode != 0:
        sys.exit(f"ffprobe failed: {out.stderr.strip()}")
    return json.loads(out.stdout)


def ratio(text):
    num, _, den = (text or "0/1").partition("/")
    return float(num) / float(den or 1) if float(den or 1) else 0.0


def grab(src, t, width, font, fps, out):
    label = f",drawtext=fontfile='{font}':text='{t:.2f} s':x=6:y=6:fontsize=20:fontcolor=white:box=1:boxcolor=black@0.7:boxborderw=4" if font else ""
    # -ss returns the first frame at or after the time: seek half a frame early to get the frame shown at t.
    seek = max(t - 0.5 / max(fps, 1), 0)
    ffmpeg("-ss", f"{seek:.4f}", "-i", str(src), "-frames:v", "1", "-vf", f"scale={width}:-2{label}", "-update", "1", str(out))
    return out.is_file()


def tile(frames, cols, out):
    if not frames:
        return False
    work = out.parent / (out.stem + "_frames")
    work.mkdir(exist_ok=True)
    for old in work.glob("*.png"):
        old.unlink()
    for i, frame in enumerate(frames):
        frame.rename(work / f"{i:03d}.png")
    rows = -(-len(frames) // cols)
    ffmpeg("-i", str(work / "%03d.png"), "-vf", f"tile={cols}x{rows}:padding=6:margin=6:color=0x404040",
           "-frames:v", "1", "-update", "1", "-q:v", "3", str(out))
    return out.is_file()


def sheet(src, times, width, cols, font, fps, out):
    frames = []
    for i, t in enumerate(times):
        frame = out.parent / f"_{out.stem}_{i:03d}.png"
        if grab(src, t, width, font, fps, frame):
            frames.append(frame)
    return tile(frames, cols, out)


def spans(log, name):
    starts = [float(x) for x in re.findall(rf"{name}_start:\s*([\d.]+)", log)]
    ends = [float(x) for x in re.findall(rf"{name}_end:\s*([\d.]+)", log)]
    return list(zip(starts, ends + [None] * (len(starts) - len(ends))))


def faststart(path):
    with open(path, "rb") as handle:
        while True:
            head = handle.read(8)
            if len(head) < 8:
                return None
            size, kind = int.from_bytes(head[:4], "big"), head[4:].decode("latin-1")
            if kind in ("moov", "mdat"):
                return kind == "moov"
            if size == 1:
                size = int.from_bytes(handle.read(8), "big") - 8
            elif size == 0:
                return None
            handle.seek(size - 8, 1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("video")
    parser.add_argument("--cuts", default="", help="planned cut times in seconds, comma separated; else detected")
    parser.add_argument("--lufs", type=float, default=-14.0, help="integrated loudness target")
    parser.add_argument("--expect", default="", help="WxH@fps the delivery must have")
    parser.add_argument("--frames", type=int, default=12)
    args = parser.parse_args()
    src = Path(args.video)
    out = Path("video/checks") / src.stem
    out.mkdir(parents=True, exist_ok=True)
    warn = []
    info = probe(src)
    video = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    audio = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    duration = float(info["format"].get("duration", 0))
    if video is None:
        sys.exit("no video stream")
    w, h = video["width"], video["height"]
    fps, avg = ratio(video.get("r_frame_rate")), ratio(video.get("avg_frame_rate"))
    tags = "/".join(video.get(k, "?") for k in ("color_primaries", "color_transfer", "color_space"))
    print(f"file: {src}  {duration:.2f} s  {w}x{h}  SAR {video.get('sample_aspect_ratio', '1:1')}  "
          f"{fps:.3f} fps (average {avg:.3f})  {video['codec_name']} {video.get('profile', '')} "
          f"{video.get('pix_fmt')}  colour {tags} {video.get('color_range', '?')}")
    if audio:
        print(f"audio: {audio['codec_name']} {audio.get('sample_rate')} Hz {audio.get('channels')} ch")
    else:
        warn.append("no audio stream: the film is silent")
    if video.get("pix_fmt") not in ("yuv420p", "yuvj420p"):
        warn.append(f"pix_fmt {video.get('pix_fmt')}: many players and phones want yuv420p")
    if "?" in tags or "unknown" in tags:
        warn.append("colour is untagged or half tagged: players guess; end the chain with "
                    "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv")
    if video.get("sample_aspect_ratio") not in (None, "1:1", "0:1"):
        warn.append(f"non-square pixels (SAR {video['sample_aspect_ratio']}): set setsar=1")
    if w % 2 or h % 2:
        warn.append("odd frame size: many encoders and players refuse it")
    if abs(fps - avg) > 0.01 * max(fps, 1):
        warn.append("variable frame rate: conform to a constant rate before editing")
    if args.expect:
        want = re.fullmatch(r"(\d+)x(\d+)(?:@([\d.]+))?", args.expect)
        if want and (int(want[1]), int(want[2])) != (w, h):
            warn.append(f"size {w}x{h}, expected {want[1]}x{want[2]}")
        if want and want[3] and abs(float(want[3]) - fps) > 0.01:
            warn.append(f"{fps:.3f} fps, expected {want[3]}")
    if src.suffix.lower() in (".mp4", ".mov", ".m4v") and faststart(src) is False:
        warn.append("moov after mdat: add -movflags +faststart so the web plays it before it downloads")

    log = ffmpeg("-i", str(src), "-an", "-vf", "blackdetect=d=0.1:pix_th=0.10,freezedetect=n=-60dB:d=0.5,scdet=threshold=12",
                 "-f", "null", "-").stderr
    cuts = [float(x) for x in args.cuts.split(",") if x.strip()] if args.cuts else \
        [float(x) for x in re.findall(r"lavfi\.scd\.time:\s*([\d.]+)", log)]
    bounds = [0.0, *sorted(cuts), duration]
    shots = [round(b - a, 2) for a, b in zip(bounds, bounds[1:])]
    print(f"cuts ({'planned' if args.cuts else 'detected'}): {len(cuts)} at " + " ".join(f"{c:.2f}" for c in cuts))
    if shots:
        ordered = sorted(shots)
        print(f"shot lengths: {ordered[0]:.2f}-{ordered[-1]:.2f} s, median {ordered[len(ordered) // 2]:.2f} s")
    for a, b in spans(log, "black"):
        print(f"black: {a:.2f}-{duration if b is None else b:.2f}")
        if a < 0.05:
            warn.append("the first frame is black: it is the thumbnail on most players")
        elif b is None or b < duration - 0.05:
            warn.append(f"black frames at {a:.2f} s inside the film")
    for a, b in spans(log, "freeze"):
        end = duration if b is None else b
        print(f"frozen picture: {a:.2f}-{end:.2f} ({end - a:.2f} s)")
        if end - a > 3:
            warn.append(f"picture frozen {end - a:.1f} s from {a:.2f}: a planned hold, or a clip shorter than its slot?")

    if audio:
        alog = ffmpeg("-i", str(src), "-vn", "-af", "ebur128=peak=true:framelog=info,silencedetect=noise=-50dB:d=0.6",
                      "-f", "null", "-").stderr
        summary = alog[alog.rfind("Summary:"):]
        lufs = re.search(r"I:\s*(-?[\d.]+) LUFS", summary)
        lra = re.search(r"LRA:\s*(-?[\d.]+) LU", summary)
        peak = re.search(r"Peak:\s*(-?[\d.]+|-inf) dBFS", summary)
        if lufs and peak:
            print(f"loudness: {lufs[1]} LUFS integrated, true peak {peak[1]} dBTP, range {lra[1] if lra else '?'} LU")
            if abs(float(lufs[1]) - args.lufs) > 1.0:
                warn.append(f"loudness {lufs[1]} LUFS, target {args.lufs:g}: normalise the final mix")
            if peak[1] != "-inf" and float(peak[1]) > -1.0:
                warn.append(f"true peak {peak[1]} dBTP: over -1 clips after lossy encoding")
        short = {}
        for t, s in re.findall(r"t:\s*([\d.]+)\s+TARGET:.*?S:\s*(-?[\d.]+|-inf)", alog):
            short[int(float(t) // 2) * 2] = s
        print("short-term (3 s) loudness at the end of each 2 s, LUFS: "
              + " ".join(f"{k}s:{float(v):.0f}" for k, v in sorted(short.items())))
        for a, b in spans(alog, "silence"):
            print(f"silence: {a:.2f}-{duration if b is None else b:.2f}")

    frames = max(args.frames, 2)
    times = [duration * i / (frames - 1) for i in range(frames)]
    times[-1] = max(duration - 1 / max(fps, 1), 0)
    font = label_font()
    portrait = h > w
    cols = 6 if portrait else 4
    width = (1900 // cols) // 2 * 2
    sheet(src, times, width, cols, font, fps, out / "sheet.jpg")
    sheet(src, times[1:-1], 360, 4 if portrait else 3, font, fps, out / "phone.jpg")
    if cuts:
        step = 1 / max(fps, 1)
        near = [t for c in cuts[:10] for t in (c - 0.3, c - step, c, c + 0.3)]
        sheet(src, near, 400 if not portrait else 240, 4, font, fps, out / "cuts.jpg")
        if len(cuts) > 10:
            print(f"cuts.jpg shows the first 10 of {len(cuts)} cuts: pass --cuts with the others to see them")
    print(f"sheets: {out}/sheet.jpg (frames at the times printed on them), {out}/phone.jpg (360 px wide, "
          f"as on a phone){', ' + str(out) + '/cuts.jpg (each row: 0.3 s before, last frame, first frame, 0.3 s after)' if cuts else ''}")
    if not font:
        warn.append("no font file found for the time labels: sheets are unlabelled")
    for line in warn:
        print("WARN:", line)
    print("no problems measured" if not warn else f"{len(warn)} warning(s)")


main()
```

What it measures, and what each finding usually means:

| Report line | Look for |
| --- | --- |
| `file:` | size, frame rate, pixel format and colour tags against the delivery spec |
| `cuts`, `shot lengths` | detected cuts against your plan (a missing cut is a slot that held the wrong clip; an extra one is a flash); a narrow spread of shot lengths reads as a slideshow |
| `black` | a black first frame (the thumbnail), black frames between parts (a gap in the timeline) |
| `frozen picture` | a planned hold, or a clip shorter than its slot holding its last frame |
| `loudness`, `short-term` | the target and the peak; sections much quieter or louder than the rest (an end card 15 dB down, effects over speech) |
| `silence` | dropouts nobody planned; speech missing where the transcript says words |
| `WARN` | every one is fixed, or kept on purpose with the reason in the report |

A WARN is a question, not a verdict: a frozen title card held 4 s may be exactly the plan.

## 2. Look

Read each sheet with `read_file`. The description you get is a Vision model's, steered
by the person's request rather than your question, so read it critically: does it name
the things the SPEC says are in each shot? When it does not mention something you need
to know (is the caption inside the frame? is the logo legible?), make a picture that
answers it: crop the region at a time (`ffmpeg -ss T -i FILE -frames:v 1 -vf "crop=W:H:X:Y" -update 1 video/checks/crop.png`),
or put the two states side by side (`hstack`), and read that.

- **sheet.jpg**: describe each frame in one sentence as a stranger would, naming every
  object. An object you would have to explain is a problem. Do the frames, in order,
  tell the storyline? Cover the words: do the pictures alone? Does the first frame work
  as a thumbnail? Compare each frame with its shot in `SPEC.md`.
- **cuts.jpg**: each row is 0.3 s before a cut, the last frame before it, the first after
  it, 0.3 s after. A jump in position or colour where a match was planned, a black or
  wrong frame at the seam, an overlay or caption that disappears a frame early.
- **phone.jpg**: frames at 360 px wide, the size a phone shows them. Every word meant to
  be read must be readable here; a 28 px label at 1080 is about 9 px on this sheet.
- **The banned list** (`story.md` § 8): name every default the frames show. Each one
  goes into the BANNED line of `SPEC.md` and gets fixed first.
- **The safe zones** for the platform (`formats.md`): text and faces inside them.

Trust measurements over your eye where they disagree: a clipped word or a 0.4 s line looks
fine on a sheet.

## 3. Notes and fixes

Write each problem as one line: `t=4.2s · where · problem → exact change · what stays`,
and rank it:

- **P0** breaks the film or the floor: unreadable or wrong text, a black thumbnail, a
  caption under the platform's buttons, clipping, a click at every cut, a banned default
  in the hero shot, a claim the source does not support.
- **P1** weakens it: a dead stretch, a soft payoff, a seam that jumps, music fighting the
  voice, a monotone pace.
- **P2** polish.

Fix every P0 and the P1s worth their time: text first, then timing, then detail. Change
one layer per round (picture, then motion, then sound) so you know what each change did,
keep the previous version (`name_v1.mp4`, `name_v2.mp4`), re-render, re-run `check.py`.
**At most three rounds**: what is still open after the third goes into the report as open,
instead of a fourth loop. A film that feels busy loses a third of its motion. Never score
the film out of 10: a score finds nothing to fix.

A fresh pair of eyes, when the film will be published and a `helper` is available: give it
only `SPEC.md`, the sheets and the report, and ask for P0 and P1 lines in the format above,
"to criticise, not to praise". Keep the editing to yourself.

## 4. What the report says

The creative choices and the storylines not built; what was measured and what was only
looked at; that nobody listened to the sound; the weakest shot and what you would change
with more time; the warnings kept on purpose and why; placeholders and licences the person
must confirm. Write it in `video/REVIEW.md` too, so the next turn reads it before changing
anything.
