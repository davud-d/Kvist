# Delivery: platforms, safe zones, encodes

Platforms change their limits (length, file size, accepted codecs) often; the numbers
below are the stable part. When a limit matters (a file near a cap, a length near a
cut-off), look up the platform's current help page with `web_search` and say which
date's numbers you used.

## Shapes

| Where | Frame | fps | Notes |
| --- | --- | --- | --- |
| YouTube, the web, presentations | 1920×1080 (3840×2160 when the source is 4K) | match the source; 24, 25, 30, 50, 60 | the default for anything not named |
| Reels, TikTok, Shorts, Stories, VK Clips | 1080×1920 | 30 (60 for fast motion) | recompose, never letterbox a landscape film |
| Feed post (Instagram, Facebook, LinkedIn) | 1080×1350 (4:5) or 1080×1080 | 30 | 4:5 takes the most room in a feed |
| Telegram video | up to 1920×1080, any aspect | 30 | sends as MP4 H.264 AAC; a round "video message" is square, at most 640×640 and 60 s |
| X / Twitter | 1920×1080 or 1080×1920 | 30–60 | MP4 H.264 AAC |
| Presentations, kiosks, a looping banner | the screen's own size | 30 | often silent: the picture carries everything |

Frame rate: keep the source's own rate unless the delivery demands another; 24↔30
conversions judder. Screen recordings and UI animation look best at 30 or 60.

## Safe zones

- **Landscape**: action-safe is the frame minus 5 % on each side; title-safe minus 10 %.
  Words that must be read stay inside title-safe.
- **Vertical 1080×1920** for TikTok, Reels and Shorts together: words and faces between
  y = 288 and y = 1248 px, x = 120 to 888 px, narrowing to x ≤ 780 below y = 840 where
  TikTok's buttons widen. Above is the status bar and the search, below the caption,
  handle and buttons, on the right the action rail. Outside that box only texture and
  background. Captions sit at the bottom of the box (their bottom edge about y = 1248).
  Ads and some apps reserve more at the bottom.
- `check.py`'s `phone.jpg` shows the frames at phone size; to see the zones, draw them
  on a copy of a frame (`drawbox=x=120:y=288:w=768:h=960:color=red@0.6:t=4`) and read that.

## Encode settings

The delivery encode from `references/ffmpeg.md`, with these per target:

| Target | Video | Audio |
| --- | --- | --- |
| YouTube master | H.264 High, `-crf 16–18 -preset slow`, `-g` half the fps (closed GOP), yuv420p, bt709 | AAC-LC 48 kHz stereo, 320–384 kb/s |
| Social (Reels, TikTok, Shorts, Telegram) | H.264 High, `-crf 18–20`, or about 8–12 Mb/s at 1080×1920 | AAC 48 kHz stereo 192–256 kb/s |
| Web page `<video>` | H.264 `-crf 22–24` plus, optionally, AV1 (`-c:v libsvtav1 -crf 35 -preset 6`) or VP9 (`-c:v libvpx-vp9 -crf 32 -b:v 0`) in WebM as a second source | AAC 128–160 kb/s (Opus 96–128 kb/s in WebM) |
| Archive / hand-off to an editor | ProRes 422 HQ `-c:v prores_ks -profile:v 3` in `.mov`, or the delivery at `-crf 12` | PCM 48 kHz 24-bit |

Always `-movflags +faststart` for MP4 and MOV that will be streamed, and the bt709 tags.
The graphics card's encoder (NVENC, VAAPI, Quick Sync, AMF, VideoToolbox) is many times
faster and a little less efficient per megabyte; `encoders.py` picks the one this computer
can use, and when to prefer it is in `references/ffmpeg.md` § The graphics card. HEVC in MP4
needs `-tag:v hvc1` for Apple players.

## Loudness by destination

| Destination | Integrated | True peak |
| --- | --- | --- |
| YouTube, Instagram, TikTok, the web | −14 LUFS | −1 dBTP (−1.5 to −2 if re-encoded) |
| Podcasts, Apple platforms | −16 LUFS | −1 dBTP |
| Broadcast (EBU R128) | −23 LUFS | −1 dBTP |
| A presentation played in a room | −16 to −18 LUFS | −1 dBTP |

Platforms turn loud files down, not quiet ones up: a −20 LUFS film plays quieter than
everything around it.

## A file size limit

Two-pass encoding to a size: video bitrate (kb/s) = size (MB) × 8192 / duration (s) −
audio bitrate, minus about 3 % for the container.

```
ffmpeg -y -i IN -c:v libx264 -preset slow -b:v 2400k -pass 1 -passlogfile video/build/p -an -f null -
ffmpeg -y -i IN -c:v libx264 -preset slow -b:v 2400k -pass 2 -passlogfile video/build/p -c:a aac -b:a 128k -movflags +faststart OUT.mp4
```

Under about 1 Mb/s at 1080p the picture breaks down: lower the resolution (720p) before
starving it. Shorten the film before lowering the quality of all of it.

## GIF and silent loops

A GIF is for a few seconds of UI or a reaction, at most 640 px wide and 10–15 fps; it is
huge and has 256 colours. Make the palette from the clip itself:

```
ffmpeg -i IN -vf "fps=12,scale=640:-1:flags=lanczos,split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=3" -loop 0 OUT.gif
```

Where the page or app accepts video, a muted looping MP4 or WebM is a fraction of the size
and full colour: prefer it, and say so.

## Thumbnails and posters

The first frame is the thumbnail on most players; YouTube and some apps take an uploaded
image instead. A poster frame for a web `<video>`: the most telling frame of the film as a
JPEG at the frame's size (`ffmpeg -ss T -i OUT.mp4 -frames:v 1 -q:v 2 -update 1 poster.jpg`).
A thumbnail with text follows the same type rules as the film and reads at 320 px wide.
