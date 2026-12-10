# Sound

Sound is half of how a film feels, and it is where generated video sounds cheapest. You
cannot hear it: every decision here is made from measurements and from the picture, and
the report says the mix was measured, not heard.

## When a film gets sound

- A film over about 15 s that tells something gets a music bed and effects on a few
  visible actions, unless the person asked for silence or it will autoplay muted in a
  feed (then type and picture carry it alone, and it still gets sound for those who
  unmute).
- Footage with its own sound keeps it as the base; music goes under it or not at all.
- A voiceover only when asked, or when the source is spoken.
- Each storyline in `story.md` says its sound in one line: the bed's feel and tempo, the
  one moment the music changes, which actions get effects.

## The clock

- **Narrated**: the voice is the clock. Each shot starts on its anchor word; text lands
  on the word that says it. Get word times from the transcript (`captions.md`).
- **Music only**: the music is the clock. Cuts on beats, the payoff and the name on
  strong beats, layout changes on bars (`motion.md` for the beat arithmetic).
- Let the sound act the story when it fits: the old way near silence, the music opens
  when the answer appears; or the music holds back until the payoff.

## Music

- **The person's own track first**, as given. Otherwise only music you can name a licence
  for: tracks from a library the person subscribes to, or Creative Commons / public
  domain tracks whose licence permits this use (CC BY needs a credit; NC forbids
  commercial use; ND forbids editing). Say the licence in the report. A track found
  online with no licence is not usable, however good.
- **No source, no music**: deliver with the footage's own sound or silent, say so in one
  line, and say how to add a track later (the script takes it as one input). Do not spend
  the run synthesising music from sine waves: nobody can hear whether it is good, and it
  sounds like a test tone.
- Choose by feel and tempo, not by subject ("tense minimal pulse rising to a bright
  release, 110–120 BPM", not "tech music"). Offer two contrasting beds when the person
  can listen; music taste is theirs.
- **Enter at a strong bar**, not at a long quiet intro; trim the bed's start with `-ss`.
  End on the track's own ending or on a bar line with a 1–2 s fade under the end card,
  never cut mid-phrase. A loop shorter than the film: crossfade the loop points on a bar
  (`acrossfade=d=0.5`).
- **Find tempo and sections by measurement** when no tool reports BPM: the onsets show
  in `ebur128` momentary loudness and in a waveform image
  (`ffmpeg -i bed.wav -filter_complex "showwavespic=s=1920x240:split_channels=1" -frames:v 1 -update 1 video/checks/bed_wave.png`);
  read the beat from the person's track data or a known BPM when it is calm music,
  where any tracker invents a grid.

## Effects

Few and exact: every effect has a cause on screen, and too many read as a template.

| Sound | Only on |
| --- | --- |
| click | a real click on screen |
| whoosh | a scene change or a large element moving fast, not every cut |
| soft key ticks | text arriving letter by letter |
| pop | a badge or a number landing |
| riser into a hit | the payoff or the name, once in the film |

- Place an effect so its first strong transient lands on, or one frame after, its picture
  (light arrives before sound; early sound feels wrong sooner than late). Most effect
  files start with a little silence or a build: measure where the transient is (the first
  momentary loudness jump in `ebur128`, or a waveform image) and start the file that much
  earlier with `adelay` or `-itsoffset`.
- Each hit sits 3–6 dB over the bed. Rotate two or three takes of a repeated sound; the
  same whoosh on every cut is the commonest tell.
- No synthesised beeps and tones as "sound design".
- Effects need a licence like music; an effect library the person owns, CC0 sets, or
  sounds recorded or made from the film's own material.

## Voice

- **The person's own recording** first: clean it gently.
  `highpass=f=80,afftdn=nr=10:nf=-30,acompressor=threshold=-20dB:ratio=3:attack=10:release=200`
  (rumble, steady hiss, evening out), and listen-free checks: measure that the result is
  not pumping (loudness range stays similar) and not clipped.
- **Text-to-speech** only when asked. A local engine (`which piper`) is free and offline
  but sounds synthetic; say so, and offer the person's own voice as the better option.
  Write the script for speech: short sentences, numbers as words where they are read
  aloud, names spelled as said. Generate one file per phrase so the picture can cue on it.
- The screen never repeats the spoken sentence word for word; captions are the exception.

## Mixing

- **Seams**: a 10–30 ms `afade` in and out at every audio cut; without it every cut clicks.
  J- and L-cuts (`motion.md`) need the audio parts placed separately from the picture.
- **Music under speech** about 12–18 dB under the voice. Ducking keyed by the voice
  (tested):

```
[voice]asplit[v][key];
[bed][key]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[ducked];
[v][ducked]amix=inputs=2:duration=first:normalize=0[mix]
```

  `amix` divides by the number of inputs unless `normalize=0`; set the bed's level with
  `volume` first (0.15–0.3 under speech). Ramp the bed out before an end card instead of
  letting its tail decay under the last line.
- **Phone speakers** play almost nothing under 150 Hz: a bed that is mostly bass vanishes
  on a phone, and a voice with a lot of it sounds muddy. `highpass=f=100` on the bed under
  a voice helps both.

## Loudness

Master once, at the end, on the whole mix, in two passes: the first measures, the second
applies a linear gain (no pumping). Targets: −14 LUFS for YouTube, Instagram, TikTok and
most of the web; −16 for podcasts and some apps; −23 for broadcast (EBU R128); true peak
at or below −1 dBTP (−1.5 to −2 when the file will be re-encoded by a platform).

```python
import json, re, subprocess, sys
src, dst, target = sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "-14"
first = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", src, "-af",
    f"loudnorm=I={target}:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"],
    capture_output=True, text=True).stderr
m = json.loads(re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", first).group(0))
f = (f"loudnorm=I={target}:TP=-1.5:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}"
     f":measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")
codec = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name",
    "-of", "csv=p=0", src], capture_output=True, text=True).stdout.strip()
tag = ["-tag:v", "hvc1"] if codec == "hevc" else []  # Apple players refuse HEVC in MP4 under the default tag
subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", src, "-af", f,
    "-ar", "48000", "-c:v", "copy", *tag, "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", dst], check=True)
```

Save it as `video/tools/loudness.py` and run `python3 video/tools/loudness.py
video/build/film.mp4 video/out/film_v1.mp4 -14`. It copies the picture and encodes the
sound once. `loudnorm` falls back from linear to dynamic mode when the range is too wide;
the second measurement (`check.py`) shows the result either way.

Then measure per section, not just the whole: `check.py` prints short-term loudness every
2 s. An end card 15 dB under the dialogue, effects louder than speech, or a silent
stretch nobody planned is a bug to fix before delivery.
