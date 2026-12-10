# Editing the person's footage

Talking heads, interviews, tutorials, screen recordings, trips, events: the material
exists and the job is to find the film in it. Audio leads: cut candidates come from
speech and silence, and the picture is checked at the points you decide on. Never cut
picture and sound as if they were separate: every cut must work on both.

## 1. Inventory

- Probe every file (`references/ffmpeg.md` § Probe) and list them with duration, size,
  frame rate (variable?), rotation, HDR, sound. Phone clips are often variable frame rate,
  rotated and HLG HDR; screen recordings variable frame rate with odd sizes.
- Run `check.py` on each source for a sheet (the cuts it detects inside a source show
  where the camera stopped or the scene changed). Order clips by capture time
  (`ffprobe -show_entries format_tags=creation_time`) when the story is chronological.
- Note what is unusable: out of focus, dark, shaky, clipped sound, wind. Look before
  rejecting: a low-texture sky measures "blurry".
- If an `video/edit.md` exists from an earlier session, read it first and say in one line
  what was done last time.

## 2. Transcribe the sources

Speech is the map of footage that talks. Transcribe each source once with word timings
(`references/captions.md` § Words with times) into `video/build/words/<source>.json`, and
keep it: a transcript is never redone unless the source changed. Then pack it into lines a
person (and you) can read at a glance, one phrase per line, broken at pauses:

```python
import json, sys
from pathlib import Path
for path in sys.argv[1:]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    words = [w for s in data["segments"] for w in s.get("words", [])] if isinstance(data, dict) else data
    print(f"## {Path(path).stem}")
    line, start, last = [], None, None
    for w in words:
        text, a, b = (w.get("word") or w.get("text")).strip(), float(w["start"]), float(w["end"])
        if line and a - last >= 0.5:
            print(f"  [{start:07.2f}-{last:07.2f}] {' '.join(line)}")
            line = []
        if not line:
            start = a
        line.append(text)
        last = b
    if line:
        print(f"  [{start:07.2f}-{last:07.2f}] {' '.join(line)}")
```

Save it as `video/tools/pack.py`, run `python3 video/tools/pack.py video/build/words/*.json`,
and keep its output as `video/build/takes.md`. Read the transcript for slips, false
starts, repeated takes and the lines that carry the point.

## 3. Propose before cutting

Describe what you found in plain words, then propose the cut in 4–8 sentences: the shape
(hook → … → end), which take of each beat and why, what goes, the target length, captions,
music, grade, aspect. Ask with `ask_user` and wait: a cut built on a wrong guess about what
matters is rebuilt from the top. When nobody can answer, go with the proposal and report it.

Shapes that fit most footage (adapt or invent): a tutorial goes intro → setup → steps →
pitfalls → recap; an interview question → answer → follow-up; a product demo hook →
problem → solution → proof → next step; a trip arrival → highlights → quiet moments →
departure.

## 4. The edit list

Write the cut as data before rendering, `video/edit.json`, one range per entry in output
order, each with its reason:

```json
{"ranges": [
  {"source": "../footage/C0103.MP4", "start": 2.42, "end": 6.85, "beat": "hook",
   "quote": "Ninety percent of this work is wasted.", "reason": "cleanest take, before the slip at 38.4"}
]}
```

`render.sh` turns each range into a `seg` call (`references/ffmpeg.md`). The list is the
truth: a change is an edit to the list and a re-render, never a patch on the output.

Cut rules, each from a failure:

- **Edges on word boundaries**, padded 30–200 ms (tighter for fast social cuts, looser
  for calm ones): transcript times drift 50–100 ms, and a clipped consonant is audible.
- **Silences of 0.4 s or more** are the cleanest cut points; 0.15–0.4 s works with a
  look at the frames; under 0.15 s is inside a phrase.
- **Keep the reaction.** A laugh, a nod, a breath after a punchline is part of the beat:
  extend past it.
- **Between speakers** leave 0.3–0.6 s of air; less for fast edits, more for calm ones.
- **Remove fillers that interrupt**, not every one: "um", "uh", «э-э», «ну», «как бы»
  that break a sentence go; one that carries hesitation the speaker meant stays. A talk
  with every pause removed sounds like a machine.
- **Pauses**: shorten long pauses to 0.2–0.4 s rather than deleting them. FFmpeg's
  `silencedetect=noise=-35dB:d=0.5` lists them; set the threshold from the measured
  noise floor (`check.py` silence lines, or `astats`), since room tone differs.
  `auto-editor`, when installed, does the same job; check its cuts the same way.
- **10–30 ms audio fades at every cut** (the `seg` function has them).

## 5. Hiding cuts in a talking head

- **Punch-in**: alternate the framing between two sizes on cuts (100 % and 112–118 %,
  re-centred on the face): the cut reads as a camera change instead of a jump. Never
  more than two or three sizes in a film.
- **B-roll** over the cut: the picture shows what the voice names (the product, the
  screen, the place) while the sound runs on. Cut B-roll on the sentence, not the word.
- **Never a crossfade** inside one shot of one person: it looks like a ghost.

## 6. Screen recordings

- Conform the variable frame rate first, then cut dead time (loading, typing a long
  password, searching for a menu): shorten it or speed it up 2–8× with `setpts`, with
  the sound muted or replaced while fast.
- Zoom into where the action is when the UI is small: an eased crop toward the cursor's
  region, held while the action happens, eased back out; at most a 2× crop of the
  source's pixels or the text goes soft. Scale the crop with `flags=lanczos`.
- Blur or cover anything private (names, emails, tokens, other tabs) with `boxblur` on a
  region (`crop`, `boxblur=20`, `overlay` back) for the whole time it is visible, and
  check the frames before and after.

## 7. Picture fixes

- **Shaky footage**: two passes,
  `vidstabdetect=shakiness=5:result=video/build/a.trf` then
  `vidstabtransform=input=video/build/a.trf:smoothing=15,unsharp=5:5:0.6`. Stabilising
  crops the edges; check the frames.
- **Noise** in dark footage: `hqdn3d=2:1:3:3` lightly; heavy denoising makes skin plastic.
- **Several cameras**: match them to each other before any look (exposure and white
  balance on a frame filmed at the same moment), then grade the whole film one way.
  Sync them by the sound: a clap, or the cross-correlation of the two audio tracks.
- **Colour**: correct first (exposure, white balance, contrast), a look only when asked
  (`references/ffmpeg.md` § Colour). Skin is the test: check it on a frame.

## 8. Another shape

- **16:9 to 9:16**: recompose, do not squeeze. Crop a 9:16 window around the subject
  (`crop=ih*9/16:ih:X:0`, X on the subject, moving with eased steps only when the subject
  moves), or place the landscape shot in the middle over a blurred enlarged copy when the
  whole frame matters. Text and captions are re-laid for the new frame, not scaled.
- **9:16 to 16:9**: the subject on one third, the rest a blurred copy or a designed
  ground; never black bars around a phone clip in a landscape film.
- Every shape gets its own `check.py` run: a crop that looked right in one shot cuts a
  face off in the next.

## 9. Keep the session

Append to `video/edit.md` after each session: the date, the strategy, the decisions
(takes, cuts, look) with one-line reasons, and what is still open. The next session reads
it first.
