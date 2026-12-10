# FFmpeg: the pipeline and its traps

Every recipe on this page was run in Kvist's sandbox with FFmpeg 7–9. Check the
build once (`ffmpeg -hide_banner -filters` lists what exists; `subtitles` needs
libass, `zscale` libzimg, `drawtext` libfreetype) and say so when something is missing.

## The folder

```
video/
  SPEC.md            the decisions, as numbers (story.md)
  render.sh          the whole edit: one command rebuilds everything
  tools/             check.py, captions.py and any helper you write
  fonts/             the font files the film uses, copied in
  build/             intermediates, safe to delete
  checks/            sheets and reports from check.py
  out/               deliveries: name_v1.mp4, name_v2.mp4 ... never overwrite an approved one
```

Sources stay where the person put them and are only read.

## render.sh

One script is the single source of truth: a change is an edit to it and a re-run, never
a patch on a rendered file. Stages write into `build/` and the last one into `out/`.
Run it as `bash video/render.sh` with `"heavy": true, "gpu": true`. Kvist's sandbox runs
`bash` with one script file and no arguments, so the fast 720p pass while iterating is a
second script, `video/preview.sh`, holding two lines: `MODE=preview` and
`source "$(dirname "$0")/render.sh"`. (`python3` scripts do take arguments.) Before the
first render, run `encoders.py` (§ The graphics card) and copy `loudness.py` from
`references/sound.md` into `video/tools/`.

```bash
#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"        # paths below are relative to video/
mkdir -p build out
MODE=${MODE:-final}
if [ "$MODE" = preview ]; then W=1280; H=720; else W=1920; H=1080; fi
FPS=30
Q="-hide_banner -loglevel error -nostdin -y"
# 1. conform each source range into an intermediate: same size, fps, pixel aspect, format; PCM sound
seg() {  # seg NAME SOURCE START DURATION
  # setpts first: a source on another frame grid starts a fraction of a frame late, and fps would drop frame 0
  ffmpeg $Q -ss "$3" -i "$2" -t "$4" \
    -vf "setpts=PTS-STARTPTS,scale=$W:$H:force_original_aspect_ratio=increase:flags=lanczos,crop=$W:$H,setsar=1,fps=$FPS,format=yuv420p" \
    -af "asetpts=PTS-STARTPTS,aresample=48000,afade=t=in:d=0.02,afade=t=out:st=$(awk "BEGIN{print $4-0.02}"):d=0.02" \
    -c:v libx264 -crf 14 -preset veryfast -c:a pcm_s16le "build/$1.mov"
}
seg s01 ../footage/a.mp4 12.40 3.20
seg s02 ../footage/b.mp4 4.05 2.60
printf "file '%s'\n" s01.mov s02.mov > build/list.txt
# 2. join without re-encoding the picture
ffmpeg $Q -f concat -safe 0 -i build/list.txt -c copy build/cut.mov
# 3. graphics and captions over the cut (captions last) and the mix, into a master that loses nothing visible
ffmpeg $Q -i build/cut.mov -i build/music.wav \
  -/filter_complex graph.txt -map "[v]" -map "[a]" \
  -c:v libx264 -preset veryfast -crf 10 -pix_fmt yuv420p -c:a pcm_s24le build/master.mov
# 4. the delivery encode with the encoder encoders.py chose (the card's, or the CPU's), then loudness
source build/encoder.sh
if [ "$MODE" = preview ]; then ENC=$ENC_PREVIEW; CPU=$ENC_CPU_PREVIEW; else ENC=$ENC_FINAL; CPU=$ENC_CPU_FINAL; fi
TAG="setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
ffmpeg $Q $ENC_PRE -i build/master.mov -vf "format=yuv420p,$TAG$ENC_VF" $ENC -c:a copy build/film.mov || {
  echo "the graphics card failed during the encode: encoding on the CPU" >&2
  ffmpeg $Q -i build/master.mov -vf "format=yuv420p,$TAG" $CPU -c:a copy build/film.mov; }
python3 tools/loudness.py build/film.mov "out/film_$MODE.mp4" -14
```

`graph.txt` sits next to the script (see "Long filter graphs"). The master is one fast
generation at `-crf 10`, so the delivery encode, a second platform version or a new
loudness target is a short step from it instead of a whole re-render. Intermediates are
`.mov`, not `.mkv`: Matroska keeps time in milliseconds, and a 30 fps film copied out of it
lands its frames 1 ms early or late (measured).

## Probe

```
ffprobe -v error -show_entries format=duration:stream=index,codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,sample_aspect_ratio,pix_fmt,color_primaries,color_transfer,color_space,sample_rate,channels:stream_side_data=rotation -of json SOURCE
```

Read: `r_frame_rate` different from `avg_frame_rate` means variable frame rate; a
`rotation` of ±90 means a phone clip stored sideways (FFmpeg rotates it while
filtering; `-c copy` keeps only the tag); `color_transfer` `smpte2084` or
`arib-std-b67` means HDR; `sample_aspect_ratio` other than `1:1` means non-square pixels.

## Conform

- Size: fill and crop `scale=W:H:force_original_aspect_ratio=increase,crop=W:H`; fit with
  bars `scale=W:H:force_original_aspect_ratio=decrease,pad=W:H:(ow-iw)/2:(oh-ih)/2`; a
  blurred copy behind instead of bars (portrait footage in landscape) via `split`, one
  branch scaled up and `gblur=sigma=30`, the other overlaid in the middle. Never stretch.
- Frame rate: `fps=30` in the filter graph (or `-fps_mode cfr -r 30`); variable-rate
  phone and screen recordings must be conformed before cutting, or sound drifts. After a
  seek, put `setpts=PTS-STARTPTS` before `fps`: a 25 fps source cut at 4.05 s starts at
  4.08, `fps` places that frame at 0.033 and the part comes out a frame short (measured:
  77 frames instead of 78, a visible skip at the join).
- Always `setsar=1` after scaling; `format=yuv420p` before an H.264 delivery.
- Sound: `aresample=48000` (add `async=1` for drifting recordings), stereo with
  `-ac 2` when the platform wants it.

## Cut

- `-ss T` before `-i` seeks fast and, when re-encoding, frame-accurately. With `-c copy`
  the cut snaps to the previous keyframe: the clip starts early or with a frozen frame.
  Cut with copy only when the start is a keyframe and nobody needs the exact frame.
- `-t DURATION` after `-i` bounds the output; `-to` means an end time.
- **`-ss` before `-i` restarts the clock at 0.** Filters that read time (`subtitles`,
  `drawtext` with `enable`, `fade` with `st`) then see 0, not T: a caption timed at 1 s
  is missing from a frame grabbed at 1 s (tested). Add `-copyts` or seek after `-i`
  when the filters must see the source's own time.

## Join

- **Concat demuxer** (fast, no re-encode): every part has the same codec, size, fps,
  pixel format, time base and audio layout; best made by the same `seg` function.
  Keep the parts' sound as PCM (`.mov`, `-c:a pcm_s16le`) and encode AAC once at the
  end: AAC parts joined by copy leave tiny gaps and clicks at every seam.
- **Concat filter** (re-encodes) for parts that differ:
  `[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a]`.
- **Crossfades**: `xfade` and `acrossfade` need inputs with identical size, fps and
  format. The offset of transition k is the sum of the durations before it minus k
  transitions: three 3 s clips with 0.5 s fades → offsets 2.5 and 5.0, total 8.0 s
  (tested). Audio: chain `acrossfade=d=0.5` the same way.

## Overlays and graphics

- A clip or picture placed at time T of the base: shift its clock, then limit it:
  `[1:v]setpts=PTS-STARTPTS+T/TB[ov];[0:v][ov]overlay=x=..:y=..:eof_action=pass:enable='between(t,T,T+D)'`.
  Without the shift the overlay shows its own middle.
- A PNG with alpha fading in: `-loop 1 -t D -i card.png`, then
  `format=rgba,fade=t=in:st=0:d=0.3:alpha=1,setpts=PTS-STARTPTS+T/TB` before the overlay.
- Picture in picture: scale the small one, add a 2–4 px border with `pad` or a rounded
  mask, place it on the 8 % margin, not in the corner pixel.
- Order in the final graph: picture → grade → graphics → captions → format. Captions last.

## Text

- `drawtext=fontfile=video/fonts/Face-Bold.ttf:textfile=video/build/line.txt:fontsize=..`
  with the text in a UTF-8 file: no escaping of quotes, colons, commas or Cyrillic
  (tested with «», ₽ and —). Inline `text=` needs `\:` for colons and `%%` for percent
  signs, and `%{...}` is an expansion unless `expansion=none`.
- Fade in: `alpha='if(lt(t,T0),0,if(lt(t,T0+0.3),(t-T0)/0.3,1))'`; centre with
  `x=(w-text_w)/2`; keep it inside the title-safe area (5 % margin each side, 10 % for
  text that must be read).
- `drawtext` draws one style per filter. For styled, multi-line, per-word or animated
  type use an ASS file and `subtitles=video/build/titles.ass:fontsdir=video/fonts`;
  set `PlayResX`/`PlayResY` to the frame size so sizes are pixels.
- In the sandbox fontconfig has no configuration file ("Fontconfig error: Cannot load
  default config file" is harmless noise); fonts are still found by file, by
  `fontsdir`, and by `fc-list :lang=ru file family` for picking one. `drawtext`
  without a font file draws a fallback monospace face.

## Colour

- RGB in (PNG, JPEG, frames from Python or a browser), H.264 out:
  `scale=out_color_matrix=bt709:out_range=tv,format=yuv420p`. Without it the conversion
  uses the SD matrix: `#FF5A00` decodes as `#FF6200` (measured).
- Tag every delivery with the filter
  `setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv` at the end
  of its chain. Current FFmpeg takes colour tags from the frames: the output options
  `-color_primaries bt709 -color_trc bt709` alone leave primaries and transfer
  "unknown" in the file (measured with x264 and NVENC), and players then guess.
- Corrections that keep footage natural: `eq=contrast=1.05:saturation=1.05:gamma=1.0`,
  `colortemperature=temperature=6000` to warm or cool, `curves=preset=...` sparingly,
  a `.cube` LUT with `lut3d=file=look.cube` only when the person gives one or asks for a
  look. Grade per segment while conforming, not over the whole cut twice. Check skin
  on a frame before keeping any colour shift.
- Grain against banding on flat or dark grounds: `noise=alls=3:allf=t` at delivery,
  or encode 10-bit (`-pix_fmt yuv420p10le`, `-profile:v high10`) when the target accepts it.

## HDR phone footage to SDR

Read the source's transfer from the probe (`smpte2084` for PQ, `arib-std-b67` for HLG,
iPhones use HLG). This chain worked where the plain one fails with "no path between
colorspaces":

```
zscale=tin=arib-std-b67:min=bt2020nc:pin=bt2020:rin=tv:t=linear:npl=100:p=bt2020,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p
```

Then tag bt709. Without tone mapping HDR footage in an SDR film looks grey and flat.

## Speed

- Picture: `setpts=PTS/2` is twice as fast; sound: `atempo=2.0` (each `atempo` takes
  0.5–2.0, chain them for more: `atempo=2,atempo=2`).
- Smooth slow motion from normal footage: `minterpolate=fps=60:mi_mode=mci` then slow
  down; it smears fast edges, so look at the frames. Footage shot at 60–120 fps slows
  cleanly with `setpts` alone.
- A speed ramp: split the clip at the ramp points and change speed per part; join
  without crossfades.

## Stills

`-loop 1 -framerate 30 -t D -i photo.jpg` makes a clip; scale and crop it like footage.
Movement on stills: `references/motion.md`.

## Long filter graphs

A `run_shell` line holds at most 2000 characters and no shell syntax. Put a graph in a
file and read it with `-/filter_complex video/build/graph.txt` (FFmpeg 7.1 and newer;
older builds: `-filter_complex_script`). Inside the file, newlines between filters are
fine and nothing needs shell quoting.

## Delivery encode

```
-vf "...,format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
-c:v libx264 -preset slow -crf 18 -profile:v high
-c:a aac -b:a 192k -ar 48000 -movflags +faststart
```

`-crf 18` is visually clean for most content; 20–23 for long talking heads, 16 for
grainy or very detailed material. Platform specifics, file-size targets and GIF are in
`references/formats.md`. Keep each delivery as `out/name_vN.mp4`.

## The graphics card

A hardware encoder (NVIDIA NVENC, AMD and Intel through VAAPI on Linux, AMF and Quick Sync
on Windows, VideoToolbox on macOS) encodes 7–20 times faster than x264 `slow` (measured:
30 s of 1080p in 7.5 s on NVENC against 171 s). At the settings below the picture is close
to x264's; x264 still packs a little more quality into each megabyte. Use the card for
previews always, and for the delivery of anything long (over about 3 minutes), 4K, or when
the person wants it quickly; for a 30-second film the CPU takes a minute or two anyway.
Decoding phone HEVC on the card (`-hwaccel auto` before `-i`) helps 4K sources.

A listed encoder proves nothing (builds include NVENC without a driver), so test it.
Copy this into `video/tools/encoders.py` and run `python3 video/tools/encoders.py` with
`"gpu": true, "heavy": true` (add `--codec hevc` or `--codec av1` when the delivery asks
for one). It tries each encoder this system can have, prints why each one failed in words
you can repeat to the person, falls back to the CPU encoder, and writes
`video/build/encoder.sh` for `render.sh`. Without `"gpu": true` Kvist's Linux sandbox
hides the card; the run's `gpu_note` then says which card the command got, or that there
is none or its driver is not loaded.

```python
"""Pick the encoder this computer can use: the graphics card's when it works, else the CPU's. Standard library only.

python3 video/tools/encoders.py [--codec h264|hevc|av1]
Run it with "gpu": true and "heavy": true. It test-encodes one second with each encoder this system can
have, says in plain words why each one that failed failed, and writes video/build/encoder.sh for render.sh:
ENC_PRE (before -i), ENC_VF (ends the -vf chain), ENC_FINAL, ENC_PREVIEW and the CPU's ENC_CPU_FINAL,
ENC_CPU_PREVIEW for when the card fails in the middle of a render.
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

CPU = {"h264": ("libx264", ["-preset", "slow", "-crf", "18"], ["-preset", "veryfast", "-crf", "23"]),
       "hevc": ("libx265", ["-preset", "slow", "-crf", "20"], ["-preset", "veryfast", "-crf", "26"]),
       "av1": ("libsvtav1", ["-preset", "5", "-crf", "30"], ["-preset", "10", "-crf", "36"])}
CQ = {"h264": "19", "hevc": "21", "av1": "28"}

REASONS = [
    (r"Unknown encoder|Encoder not found|encoder.*not found", "this FFmpeg build does not include it"),
    (r"CUDA_ERROR_NO_DEVICE|no CUDA-capable device",
     'no NVIDIA card reachable: there is none, or the command ran without "gpu": true'),
    (r"CUDA_ERROR_OPERATING_SYSTEM", 'the NVIDIA card is there but half hidden: run with "gpu": true'),
    (r"Cannot load libcuda|libcuda\.so|Cannot load libnvidia-encode|nvcuda\.dll|nvEncodeAPI",
     "the NVIDIA driver's libraries (libcuda, libnvidia-encode) are not installed"),
    (r"required nvenc API version|minimum required Nvidia driver|Driver does not support",
     "the NVIDIA driver is older than this FFmpeg needs: the person updates the driver"),
    (r"OpenEncodeSessionEx failed|No capable devices found|InitializeEncoder failed",
     "the card cannot encode this codec (older cards have no AV1 or HEVC encoder), or its encode sessions are all busy"),
    (r"No VA display found|Failed to initialise VAAPI|vaInitialize failed|Device creation failed|No such file.*renderD",
     'no VAAPI driver answers for the card (AMD: Mesa VA drivers; Intel: intel-media-driver), or no "gpu": true'),
    (r"MFX|internal MFX session|Error creating a MFX session|unsupported by hardware|Quick Sync",
     "Intel Quick Sync is unavailable: no Intel graphics, or no oneVPL / Media SDK runtime"),
    (r"amfrt|AMF failed|AMFFactory|DLL .*amf", "AMD's AMF runtime is missing (it ships with the AMD driver)"),
    (r"VTCompressionSession|cannot create compression session|kVTVideoEncoder|Error: cannot create",
     "VideoToolbox will not encode this here (a virtual Mac, or no hardware encoder for this codec)"),
    (r"Cannot allocate memory|malloc|out of memory", 'out of memory: run with "heavy": true'),
]


def candidates(codec):
    render = sorted(Path("/dev/dri").glob("renderD*"))
    vaapi_dev = str(render[0]) if render else "/dev/dri/renderD128"
    nvenc = (f"{codec}_nvenc", [], "", ["-preset", "p7", "-tune", "hq", "-rc", "vbr", "-cq", CQ[codec], "-b:v", "0",
                                        "-spatial-aq", "1"], ["-preset", "p2", "-rc", "vbr", "-cq", "28", "-b:v", "0"])
    vaapi = (f"{codec}_vaapi", ["-vaapi_device", vaapi_dev], ",format=nv12,hwupload", ["-qp", "20"], ["-qp", "28"])
    qsv = (f"{codec}_qsv", [], ",format=nv12", ["-preset", "veryslow", "-global_quality", "20"],
           ["-preset", "veryfast", "-global_quality", "28"])
    amf = (f"{codec}_amf", [], "", ["-quality", "quality", "-rc", "cqp", "-qp_i", "18", "-qp_p", "20"],
           ["-quality", "speed", "-rc", "cqp", "-qp_i", "26", "-qp_p", "28"])
    vt_quality = (f"{codec}_videotoolbox", [], "", ["-q:v", "65"], ["-q:v", "50"])
    vt_rate = (f"{codec}_videotoolbox", [], "", ["-b:v", "12M"], ["-b:v", "4M"])
    if sys.platform == "darwin":
        return [vt_quality, vt_rate]
    if sys.platform == "win32":
        return [nvenc, amf, qsv]
    if sys.platform.startswith("linux"):
        return [nvenc, vaapi, qsv]
    return [vaapi]  # the BSDs: no CUDA there, VAAPI with drm-kmod


def reason(stderr):
    for pattern, text in REASONS:
        if re.search(pattern, stderr, re.I):
            return text
    lines = [line for line in stderr.strip().splitlines() if line.strip()]
    return lines[-1][:200] if lines else "failed without a message"


def trial(name, pre, vf, args):
    done = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", *pre, "-f", "lavfi", "-i",
                           "testsrc2=s=1280x720:r=30:d=1", "-vf", f"format=yuv420p{vf}", "-c:v", name, *args,
                           "-f", "null", "-"], capture_output=True, text=True, errors="replace")
    return "" if done.returncode == 0 else reason(done.stderr)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--codec", choices=sorted(CPU), default="h264")
    codec = parser.parse_args().codec
    cpu_name, cpu_final, cpu_preview = CPU[codec]
    chosen, failures = None, []
    for name, pre, vf, final, preview in candidates(codec):
        why = trial(name, pre, vf, final)
        print(f"{name}: {'works' if not why else 'no, ' + why}")
        if not why:
            chosen = (name, pre, vf, final, preview)
            break
        failures.append(f"{name}: {why}")
    if chosen is None:
        why = trial(cpu_name, [], "", cpu_preview)
        if why:
            sys.exit(f"{cpu_name}: no, {why}. This FFmpeg cannot encode {codec} at all.")
        chosen = (cpu_name, [], "", cpu_final, cpu_preview)
        print(f"No graphics-card encoder works here{' (reasons above)' if failures else ''}. "
              f"Using {cpu_name} on the CPU: the same picture, slower.")
    name, pre, vf, final, preview = chosen
    out = Path("video/build/encoder.sh")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join([
        f'ENC_NAME="{name}"', f'ENC_PRE="{" ".join(pre)}"', f'ENC_VF="{vf}"',
        f'ENC_FINAL="-c:v {name} {" ".join(final)}"', f'ENC_PREVIEW="-c:v {name} {" ".join(preview)}"',
        f'ENC_CPU_FINAL="-c:v {cpu_name} {" ".join(cpu_final)}"',
        f'ENC_CPU_PREVIEW="-c:v {cpu_name} {" ".join(cpu_preview)}"', ""]), encoding="utf-8")
    print(f"chosen: {name}; written {out}")


if __name__ == "__main__":
    main()
```

What is verified and what is not: NVENC (H.264, HEVC, AV1) and the fallback to the CPU
were run in Kvist's Linux sandbox on an NVIDIA card. VAAPI (AMD, Intel, the BSDs), Quick
Sync, AMF and VideoToolbox follow FFmpeg's documented options and were not run on that
hardware: when one fails, the script says why and the CPU takes over, so a wrong guess
costs time, not the film. Tell the person which encoder made their file.

Consumer NVIDIA cards run a limited number of encodes at once (8 on current drivers): render
segments in sequence, or at most a few in parallel.

## Traps

| Symptom | Cause and fix |
| --- | --- |
| "Error while opening encoder", "malloc … failed" | the sandbox's 2 GB memory cap: run with `heavy: true` |
| killed by signal 24 or 25, a file stuck at 64 MB | the CPU or file-size cap: run with `heavy: true` |
| the clip starts early or frozen after `-c copy` | the cut snapped to a keyframe: re-encode the cut |
| captions or fades missing at a seek point | `-ss` before `-i` restarted the clock: `-copyts` or seek after `-i` |
| clicks at every cut | no fades at the seams (10–30 ms `afade`), or AAC parts joined by copy |
| sound drifts out of sync over minutes | variable frame rate source: conform with `fps=`, `aresample=async=1` |
| colours shifted, brand colour wrong | RGB→YUV with the default matrix: the bt709 conversion above |
| `check.py`: colour untagged although `-color_primaries` was given | tags come from the frames now: `setparams=…` at the end of the chain |
| grey, flat picture from a phone | HDR source through an SDR path: tone-map |
| "height not divisible by 2" | odd size: `scale=-2:H` or `crop=trunc(iw/2)*2:trunc(ih/2)*2` |
| a 1080×1920 video plays squashed | non-square pixels left over: `setsar=1` |
| the join fails or flickers | parts differ in size, fps, pixel format or time base: conform them alike |
| `image2` complains writing one picture | add `-update 1` (or name it with `%03d` for a sequence) |
| `amix` makes everything quieter | it divides by the input count: `normalize=0` and set volumes yourself |
| loudnorm output at 192 kHz | it resamples internally: add `-ar 48000` |
| the web player waits for the whole download | no `-movflags +faststart` |
| a fallback monospace font on screen | `drawtext` without `fontfile`, or the family missing from `fontsdir` |
| the edit takes forever | `-preset slow` while iterating: `preview.sh` at 720p, and the card's encoder (`encoders.py`) |
| `CUDA_ERROR_NO_DEVICE`, "No VA display found" | the sandbox hid the card: run with `"gpu": true`; read the run's `gpu_note` for why there may be none |
| HEVC MP4 will not play on an iPhone or Mac | the default `hev1` tag: `-tag:v hvc1` (`loudness.py` sets it) |
