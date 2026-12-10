# Captions

Most social video is watched muted, and captions are how many people follow any film
at all. Bad captions are also one of the loudest tells: a fallback font, a line that
flashes for 0.3 s, captions under the platform's buttons, all-caps words bouncing in on
every video.

## Words with times

Captions come from word timings of the **finished cut**, not of the sources: after
cutting, the source times no longer match, and mapping them through every cut is where
captions drift. Transcribe the rendered film (a preview is fine; the times do not change
with the resolution).

- Extract the speech: `ffmpeg -i video/out/film_preview.mp4 -vn -ac 1 -ar 16000 video/build/speech.wav`.
- Transcribe with whatever is installed (`which whisper whisper-cli faster-whisper`).
  OpenAI's `whisper` CLI usually lives in the person's home, so it needs `"home": true`,
  and its first run downloads the model (`"network": true`):
  `whisper video/build/speech.wav --model turbo --language ru --word_timestamps True --output_format json --output_dir video/build`.
  Always name the language: detection on a short clip guesses wrong, and an English-only
  model (`*.en`) translates instead of transcribing. FFmpeg built with whisper.cpp has a
  `whisper` audio filter as well (`ffmpeg -hide_banner -filters` shows it).
- Any other tool works once its output is a JSON list of `{"text", "start", "end"}` per word.
- No speech-to-text on the machine and the person gave no script: say so and ask; never
  write captions from what you think was said.

**Read the transcript before using it.** Whisper invents text over silence and music:
"Thank you.", «Продолжение следует...», «Субтитры сделал DimaTorzok» and the like, and it
repeats lines over a silent tail. Drop words that fall inside silences
(`silencedetect=noise=-35dB:d=0.6`; speech sits around −16 to −26 dB). Names, brands and
terms come out misspelled: fix them from the person's own writing. A transcript with
more than a few nonsense words failed: retry with a larger model, or ask for the script.

## captions.py

Groups words into captions and writes a styled `.ass` (to burn in) and an `.srt` (to ship
beside the video or upload). Copy it into `video/tools/captions.py` and run it with
`python3 video/tools/captions.py video/build/speech.json --video 1080x1920 --font "Noto Sans"`.

```python
"""Word timings to captions: an .ass to burn in (styled) and an .srt to ship beside the video. Standard library only.

python3 video/tools/captions.py WORDS.json --video 1920x1080 --font "Noto Sans" [--words 5] [--chars 38]
       [--size 5.5] [--bottom 9] [--box] [--karaoke FFD400] [--fps 30]
WORDS.json: whisper's JSON (run with --word_timestamps True) or a list of {"text", "start", "end"}.
Writes WORDS.ass and WORDS.srt next to it. Caption the finished cut, so the times are the film's own.
"""
import argparse
import json
import re
from pathlib import Path


def words_of(data):
    if isinstance(data, dict):
        data = [w for seg in data.get("segments", []) for w in seg.get("words", [])]
    words = []
    for w in data:
        text = (w.get("word") or w.get("text") or "").strip()
        if text and w.get("end") is not None:
            words.append({"text": text, "start": float(w["start"]), "end": float(w["end"])})
    return words


def groups(words, max_words, max_chars, pause):
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        text = " ".join(x["text"] for x in cur)
        ends_sentence = re.search(r"[.!?…]$", w["text"])
        soft_break = re.search(r"[,;:—]$", w["text"]) and len(cur) >= 2
        too_long = nxt is not None and len(text) + 1 + len(nxt["text"]) > max_chars
        gap = nxt is not None and nxt["start"] - w["end"] >= pause
        # One word over the count is better than that word alone on the next caption,
        # and a caption never ends on a short preposition or conjunction ("в", "и", "a", "to").
        closes = nxt is not None and re.search(r"[,;:.!?…]$", nxt["text"])
        dangling = len(w["text"]) <= 2 and w["text"].isalpha()
        full = len(cur) >= max_words and not (len(cur) <= max_words and nxt is not None and not gap
                                              and (closes or dangling))
        if nxt is None or full or ends_sentence or soft_break or too_long or gap:
            out.append(cur)
            cur = []
    return out


def timed(groups_, min_len, frame, cps=17):
    cues = []
    for i, g in enumerate(groups_):
        start, end = g[0]["start"], g[-1]["end"]
        # Stay long enough to be read, into the silence before the next caption when there is one.
        need = max(min_len, len(" ".join(x["text"] for x in g)) / cps)
        limit = groups_[i + 1][0]["start"] - 2 * frame if i + 1 < len(groups_) else end + 1.0
        end = min(max(end, start + need), max(limit, end))
        cues.append((start, end, g))
    return cues


def ass_time(t):
    cs = int(round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def srt_time(t):
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def bgr(hex_rgb, alpha="00"):
    h = hex_rgb.lstrip("#")
    return f"&H{alpha}{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("words")
    p.add_argument("--video", default="1920x1080", help="WxH of the film the captions are burned into")
    p.add_argument("--font", default="Noto Sans", help="family name of a font file in fontsdir")
    p.add_argument("--words", dest="max_words", type=int, default=6, help="most words a caption holds")
    p.add_argument("--chars", type=int, default=0, help="most characters a caption holds (default by width)")
    p.add_argument("--size", type=float, default=5.5, help="font size, %% of the frame's short side")
    p.add_argument("--bottom", type=float, default=0, help="bottom margin, %% of the height (default 8, 35 portrait)")
    p.add_argument("--box", action="store_true", help="an opaque box behind the text instead of an outline")
    p.add_argument("--karaoke", default="", help="RRGGBB: words fill with this colour as they are spoken")
    p.add_argument("--pause", type=float, default=0.3, help="a silence this long starts a new caption")
    p.add_argument("--fps", type=float, default=30)
    a = p.parse_args()
    src = Path(a.words)
    words = words_of(json.loads(src.read_text(encoding="utf-8")))
    w, h = (int(x) for x in a.video.lower().split("x"))
    portrait = h > w
    chars = a.chars or (26 if portrait else 42)
    bottom = a.bottom or (35 if portrait else 8)
    cues = timed(groups(words, a.max_words, chars, a.pause), 0.8, 1 / a.fps)
    size = round(min(w, h) * a.size / 100)
    margin_v, margin_h = round(h * bottom / 100), round(w * 0.1)
    # \kf fills a word from SecondaryColour to PrimaryColour while it is spoken: the accent is the primary.
    style = (f"Style: Cap,{a.font},{size},{bgr(a.karaoke) if a.karaoke else '&H00FFFFFF'},&H00FFFFFF,"
             f"&H00101010,&H90000000,-1,0,0,0,100,100,0,0,{3 if a.box else 1},{max(2, size // 14)},0,2,"
             f"{margin_h},{margin_h},{margin_v},1")
    lines = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}", "WrapStyle: 0",
             "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
             "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
             "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
             "MarginL, MarginR, MarginV, Encoding", style, "", "[Events]",
             "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    srt = []
    for n, (start, end, g) in enumerate(cues, 1):
        if a.karaoke:
            # Each word fills until the next one starts, so a pause inside the caption does not run ahead.
            ends = [y["start"] for y in g[1:]] + [g[-1]["end"]]
            text = " ".join(f"{{\\kf{max(1, round((e - x['start']) * 100))}}}{x['text']}" for x, e in zip(g, ends))
        else:
            text = " ".join(x["text"] for x in g)
        lines.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Cap,,0,0,0,,{text}")
        srt += [str(n), f"{srt_time(start)} --> {srt_time(end)}", " ".join(x["text"] for x in g), ""]
    src.with_suffix(".ass").write_text("\n".join(lines) + "\n", encoding="utf-8")
    src.with_suffix(".srt").write_text("\n".join(srt), encoding="utf-8")
    longest = max((len(" ".join(x["text"] for x in g)) for _, _, g in cues), default=0)
    fast = [s for s, e, g in cues if len(" ".join(x["text"] for x in g)) / max(e - s, 0.01) > 17]
    print(f"{len(cues)} captions from {len(words)} words; longest {longest} characters; "
          f"{len(fast)} read faster than 17 characters a second" + (f" (first at {fast[0]:.2f} s)" if fast else ""))


main()
```

Then burn it last in the final graph, with the font file copied into `video/fonts/`:
`subtitles=video/build/speech.ass:fontsdir=video/fonts`. The family name in `--font` must
match the font file's family exactly (`fc-list : family file` shows it), or libass picks
another face.

## Grouping and timing

What `captions.py` does by default, and why:

- **One line at a time**, at most 42 characters landscape and 26 portrait, so a caption
  is read in one glance and never covers the middle of the picture.
- **Break at meaning**: at the end of a sentence, after a comma or dash, at a pause of
  0.3 s or more, or at the word limit (6; 2–3 for fast social clips, 4–5 conversational).
  Never leave one word alone on the next caption, never end on a short preposition or
  conjunction (Russian typography says the same).
- **On screen at least 0.8 s and long enough to read** at about 17 characters a second,
  extended into the silence before the next caption and ending two frames before it, so
  consecutive captions do not merge into one flicker.
- **Reading speed**: the script counts the captions that still read faster than 17
  characters a second because speech left no room. Fix those with fewer words per
  caption or by cutting text, never with smaller type.
- A caption at exactly 0.00 s looks pre-existing: speech starting at frame 0 is a sign the
  cut needs a few frames of air before the first word.

## Style

- **Sentence case**, the film's own text face or a plain sans with full Cyrillic, bold,
  white with a dark outline (`Outline` about size/14) over mixed footage; an opaque box
  (`--box`) over busy or bright footage. Size 5–6 % of the frame's short side (`--size`,
  59 px at 1080), so 26 characters fit across a vertical frame and 42 across a wide one.
- **Placement**: landscape, the bottom 8 % margin inside title-safe; portrait (9:16),
  the bottom edge no lower than 35 % from the bottom, clear of TikTok's, Reels' and
  Shorts' captions and buttons (`references/formats.md`). Never over a face: move it up
  for that shot, or pick a frame layout that leaves room.
- **Highlight of the spoken word** (`--karaoke RRGGBB`: words fill with the accent as
  they are said) suits short social clips when the person wants that style; it is the
  default look of generated shorts, so not by habit. Uppercase, bouncing, emoji and
  per-word colours only when asked.
- **One style per film**: the same size, position and treatment from the first caption to
  the last.

## Burned or separate

- **Burned in** (`subtitles=` in the graph): vertical social clips, ads and anything that
  autoplays muted; also when the platform does not take caption files.
- **Separate file**: for YouTube, the web, courses and anything in several languages:
  upload the `.srt`, or put it in the file: MP4 `-map 0 -map 1 -c copy -c:s mov_text`
  with the `.srt` as input 1, MKV and WebM take SRT or WebVTT directly. The viewer can
  turn them off, resize them, and search engines read them.
- Translations: translate the `.srt` text cue by cue, keep the times, then check that no
  cue got longer than the reading speed allows (Russian and German run 15–35 % longer
  than English).

## Russian specifics

- «Ёлочки» for quotes, an em dash with spaces for a pause in a sentence, «ё» where the
  speaker says it, numbers with a thin non-breaking space for thousands (1 990 ₽).
- Check the font covers Cyrillic before burning: a missing glyph becomes a box. Most
  Latin-only display faces have no Cyrillic; Noto Sans, PT Sans, Inter, Montserrat,
  Manrope, IBM Plex and Golos do.
- Russian lines are longer: prefer fewer words per caption over smaller type.
