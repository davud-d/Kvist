# Motion: pacing, cuts, titles, movement

Numbers here are defaults measured on finished films; a reference the person gave,
or a moment that does otherwise on purpose, wins for its own beat.

## Pacing

- **Contrast speeds.** Montages cut every 0.15–0.8 s; a product demo holds one framing
  for 5–10 s while the thing works; a typical film averages 1.8–3 s a shot with movement
  inside the shots. Uniform shot lengths read as a slideshow: `check.py` prints the
  shortest, longest and median shot; a median with nothing around it is a warning.
- **Something new every 2–4 s**: a cut, a line, a move, a change of layout.
- **Hold before the payoff** 0.3–0.75 s; the payoff itself plays at normal speed.
- **A tempo curve**: calm opening, building middle, the fastest stretch before the payoff,
  a calm end. Not the same energy for 40 s.
- **"Too slow" means cut, not speed up.** Remove a beat or trim shot tails; speeding up
  a whole film makes everything rushed and the voice chipmunky.
- **With music**, frames per beat = fps × 60 / BPM. Compute each beat time from its index
  (`round(i × 60 / BPM × fps)` frames), never by adding a rounded step repeatedly: at
  128 BPM and 30 fps the sum drifts 2 frames in 32 beats. Cut on beats, change layout
  on bars. Beat trackers invent a grid on calm music; there, cut on phrase changes.

## Cuts

Every cut has a type and a reason you could say aloud; "it was the next shot" is not
one. When you cannot name the reason, it becomes a plain hard cut on a beat or a word.

| Cut | When |
| --- | --- |
| hard cut | the default: inside a scene, on action, on a beat or a word |
| cut on action | the same movement continues across the cut (a hand reaches, the next shot lands it) |
| match cut | one shape or position holds while everything around it changes |
| J-cut | the next shot's sound starts 0.3–1 s before its picture: leads the viewer in |
| L-cut | the outgoing sound runs 0.3–1 s under the next picture: lets a line land |
| punch-in | the same shot cut 15–30 % tighter on an emphasis: a talking head's rhythm |
| cutaway / B-roll | the picture shows what the voice names, the voice continues |
| dip | the outgoing frame darkens for 3–6 frames before a hard cut, marking a chapter |

- Cut at the fastest frame of a move, with direction and speed matching on both sides.
- Never cut between two shots that look almost the same (same size, same angle): it
  reads as a glitch (a jump cut). Change the size or the angle, or hold a B-roll over it.
- Speech: cut in a pause between words, never inside one; pad 30–200 ms; keep the breath
  before a line with the line.

## Transitions

Use a few kinds in a film, each caused by something on screen; at least two thirds of
the seams are hard cuts. Worlds never crossfade into each other: a dissolve says "time
passes" or "these two are one", and it says it every time you use it.

| Transition | FFmpeg |
| --- | --- |
| dip to black | `xfade=transition=fadeblack:duration=0.2` (short: a beat, not a fade) |
| dissolve | `xfade=transition=fade:duration=0.4–1.0`, for time passing |
| push between two frames of one world | `xfade=transition=smoothleft` (or `smoothup`) at 0.3–0.5 s, direction matching the motion |
| hard cut with an accent | the cut itself plus one sound and a 2–4 frame flash or scale on the incoming shot |

The rest of xfade's gallery (circle, pixelize, radial, diagonal, squeeze, slice, wipes)
is the PowerPoint look; use one only when the person asks for it or the brand's own
motion does it. `references/ffmpeg.md` has the offset arithmetic.

## Titles and type on screen

- **Size**: a title 5–9 % of the frame height, one or two lines; quiet lines 2.6–4 %.
  One highlighted word in the accent colour, and only because it carries the meaning.
- **Hold**: 0.5 s plus 0.3 s a word; the film's last line at least 2 s; a one- or
  two-word chapter line may hold 0.4 s. Then it leaves in 0.13–0.25 s, word by word,
  or with the scene's own move.
- **A landed title is dead still.** The motion moves to the next element, the camera or
  the world behind. A title that keeps drifting or growing reads as generated.
- **Vary the entrance within a film**; never fade-and-slide-up for every line. Options
  that work, all ASS (libass) tags inside `subtitles=`:
  - word by word: each word from transparent and 6 px blur to sharp in 0.15 s, words
    90 ms apart, no movement: `{\alpha&HFF&\blur6\t(0,150,0.5,\alpha&H00&\blur0)}word`
    with the next word's `\t` shifted by 90 ms (tested);
  - word by word from grey to ink, no position change: `\t(t1,t2,\1c&H...&)`;
  - the whole line from 8 px blur to sharp in 0.15–0.2 s;
  - a name letter by letter 0.1 s apart (never for Arabic-script text, whose letters join);
  - a line that types on: one Dialogue per growing substring, the text anchored to the
    full line's position so it does not slide as it grows (`\pos` plus `\an7`).
  The third argument of `\t` is acceleration: under 1 decelerates (an arrival), over 1
  accelerates (an exit).
- **Exits** take 40–60 % of their entrance's time. **Overlap**: the next element starts
  when the previous is 30–50 % done; fully sequential looks robotic, all at once cheap.
  **Stagger**: letters 1 frame apart, words 60–120 ms, list items 40–80 ms.
- **Never two new things at once.** The eye takes one thing, then the next.
- **Text over footage**: the brightness behind it decides the treatment. Light footage
  gets dark type or a scrim sized to the text (30–40 % black, a little wider than the
  line), not a full-width bar; busy footage gets a scrim or a calmer frame. Measure
  contrast on a frame (`design` skill, `references/visual.md`, has the script).
- **A lower third** names a person once, the first time they speak, 3–4 s, inside the
  title-safe area, the name heavier than the role.

## Eases

Linear motion looks mechanical; the same `ease-out` at 0.5 s on everything looks
generated. Ease by role:

| Role | Curve | FFmpeg / Python form, `p` = progress 0..1 |
| --- | --- | --- |
| arrival, landing | ease-out (cubic, or expo for snappier) | `1-pow(1-p,3)` |
| camera move, colour change | ease-in-out | `if(lt(p,0.5),4*pow(p,3),1-pow(-2*p+2,3)/2)` |
| exit, zoom through | ease-in | `pow(p,3)` |
| rotation, a progress bar, constant speed that is the point | linear | `p` |

In FFmpeg expressions `p` is `clip((t-T0)/D,0,1)`, with `t` the filter's time; in ASS,
`\t` with acceleration 0.5 approximates an ease-out. A spring: damping near 1 never
bounces, 0.7–0.85 reads premium, 0.4–0.6 playful; position and scale may overshoot,
opacity and colour never do.

## Movement on stills

A slow push on every photo is the slideshow tell. Give a still movement only when the
story looks at something in it (a face, a detail, a number), and move toward that thing.
Otherwise hold it, cut it on the beat, or frame it in a layout.

- **A push in FFmpeg**: `zoompan` steps in whole pixels of its input, so on a 1080p
  image a slow zoom shudders. Scale the image up first so a pixel step is small:
  `scale=-2:2160:flags=lanczos,zoompan=z='1+0.06*on/(N-1)':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=1:s=1920x1080:fps=30`
  with the image looped (`-loop 1 -framerate 30`), `N` = frames of the shot, and
  `-frames:v N`. 4–8 % over the shot is enough; 20 % reads as a zoom effect.
  Point `x`/`y` at the subject, not always at the centre.
- **Perfectly smooth or complex movement** (parallax layers, a path, rotation): draw the
  frames in Python with float positions and pipe them to FFmpeg (below).

## Graphics without a motion-graphics app

Pick the simplest engine that draws it exactly:

- **FFmpeg alone**: `drawbox`, `drawtext` (with `fontfile` and `textfile`), ASS for
  any styled or animated type, `overlay` for PNGs with alpha, `color`/`gradients`
  sources for grounds. Enough for titles, lower thirds, cards, captions, simple bars.
- **SVG** for exact vector art, logos, diagrams: write the SVG per state, render with
  `rsvg-convert -w 1920 file.svg -o frame.png`, or read it straight with `ffmpeg -i
  file.svg` when FFmpeg is built with librsvg, then overlay or sequence the PNGs.
- **Python with Pillow** (check `python3 -c "import PIL"` first) for anything animated
  frame by frame: counters, bar and line charts that draw in, typing text, parallax,
  paths. Draw each frame as an RGB image with float geometry and pipe raw frames into
  one FFmpeg process; no per-frame files, and colour stays exact with the bt709
  conversion (tested):

```python
import subprocess
from PIL import Image, ImageDraw
W, H, FPS, N = 1920, 1080, 30, 90
enc = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo",
    "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
    "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
           "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
    "-c:v", "libx264", "-crf", "14", "video/build/bar.mp4"],
    stdin=subprocess.PIPE)
for n in range(N):
    p = min(n / 45, 1)
    e = 1 - (1 - p) ** 3                       # ease-out: the bar lands and stops
    img = Image.new("RGB", (W, H), (29, 43, 47))
    ImageDraw.Draw(img).rectangle([160, 500, 160 + e * 1400, 580], fill=(255, 90, 0))
    enc.stdin.write(img.tobytes())
enc.stdin.close()
raise SystemExit(enc.wait())
```

  For alpha (a graphic laid over footage) pipe `rgba` and write a `.mov` with
  `-c:v qtrle` or PNG frames, then `overlay`. Fonts in Pillow: `ImageFont.truetype(path, size)`
  with an explicit file; for counters use a face with tabular figures, or the digits jitter.
- **An HTML page** when the person's brand already lives in CSS or the graphic is a web
  UI: build the page, capture frames with the `browser` skill's screenshots at fixed
  states, or record it; heavier, and its fonts must be checked loaded.
- **Remotion, HyperFrames, Manim** when the person asks for them or already uses them;
  they need Node or a Python package and a network install. Render to a file, then
  treat it like any other clip.

Charts on video: build in reading order (axis, reference line, the data drawing in,
one annotation on the point that matters), highlight one series and grey the rest,
no legend, the number large with tabular figures, a count-up 1.2–1.6 s then holds,
data from the source with a small source line. Never all the numbers counting at once.

## Faults and their usual causes

| Symptom | Cause |
| --- | --- |
| a shudder in a slow push | `zoompan` on a small source: scale up first, or draw in Python |
| a jump at a cut | states differ either side of the seam: look at `cuts.jpg` frames before and after |
| a title appears with no move | it was given `\pos` with no entrance; or its fade is shorter than a frame |
| the overlay shows its middle at the start of its slot | the overlay's clock was not shifted: `setpts=PTS-STARTPTS+T/TB` |
| everything feels busy | remove a third of the motion; keep the moves that lead the eye |
| "it feels like slides" | enter the next shot through something on screen; cut a move mid-flight; vary layouts |
