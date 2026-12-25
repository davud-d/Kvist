# -*- coding: utf-8 -*-
"""The bundled video skill's scripts and recipes run as written: the model copies them, so a broken one fails silently."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import kernel
from kernel.plugins.checks import check_package
from kernel.protocol.parser import _command_argv
from kernel.sandbox.terminal import TerminalExecutor
from kernel.sandbox.terminal_limits import _MAX_COMMAND_CHARS

PACKAGE = Path(kernel.__file__).parent / "skills_bundled" / "video"
FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
requires_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="FFmpeg is not installed")


def _blocks(page: str, language: str) -> list[str]:
    text = (PACKAGE / "references" / page).read_text(encoding="utf-8")
    fenced = re.findall(r"^```(\w*)\n(.*?)^```$", text, re.S | re.M)
    return [body for lang, body in fenced if lang == language]


def _script(page: str, tmp_path: Path, name: str) -> Path:
    blocks = _blocks(page, "python")
    assert len(blocks) == 1, f"{page} should hold exactly one python block"
    path = tmp_path / "video" / "tools" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(blocks[0], encoding="utf-8")
    return path


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)


def _ffmpeg(cwd: Path, *args: str) -> None:
    done = _run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args], cwd)
    assert done.returncode == 0, done.stderr


def _has_filter(name: str) -> bool:
    return FFMPEG and _run(["ffmpeg", "-hide_banner", "-h", f"filter={name}"], Path.cwd()).returncode == 0


def test_the_package_passes_the_static_checks():
    report = check_package(PACKAGE, run_sandbox=False)

    assert report.ok, report.summary()


def test_every_quoted_command_line_is_one_kvist_runs(tmp_path, monkeypatch):
    # Windows gives a line with ";" (a filter graph has it) to the shell it finds; the programs' own rules are meant here.
    monkeypatch.setattr("kernel.sandbox.script_shells.script_shell", lambda: None)
    lines = [line.strip() for page in sorted((PACKAGE / "references").glob("*.md"))
             for block in _blocks(page.name, "") for line in block.splitlines()
             if line.strip().startswith(("ffmpeg ", "ffprobe "))]
    executor = TerminalExecutor(tmp_path)

    assert len(lines) >= 4
    for line in lines:
        assert len(line) <= _MAX_COMMAND_CHARS, line
        executor._validate(_command_argv(line))


def _film(cwd: Path) -> Path:
    """A 0.5 s black start, then three shots cut at 0.5, 2.5 and 4.5 s, with a quiet tone under them."""
    (cwd / "src").mkdir()
    _ffmpeg(cwd, "-f", "lavfi", "-i", "color=black:s=640x360:r=30:d=0.5",
            "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=2",
            "-f", "lavfi", "-i", "color=0x1f6f8b:s=640x360:r=30:d=2",
            "-f", "lavfi", "-i", "smptebars=s=640x360:r=30:d=2",
            "-f", "lavfi", "-i", "sine=f=330:d=6.5:sample_rate=48000",
            "-filter_complex", "[0:v][1:v][2:v][3:v]concat=n=4:v=1:a=0,format=yuv420p[v];[4:a]volume=0.3[a]",
            "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-threads", "2", "-c:a", "aac", "src/film.mp4")
    return cwd / "src" / "film.mp4"


@requires_ffmpeg
def test_check_py_finds_the_cuts_the_black_thumbnail_and_the_loudness(tmp_path):
    script = _script("verify.md", tmp_path, "check.py")
    _film(tmp_path)

    done = _run([sys.executable, "-I", str(script), "src/film.mp4", "--expect", "640x360@30"], tmp_path)

    assert done.returncode == 0, done.stderr
    report = done.stdout
    cuts = [float(x) for x in re.search(r"cuts \(detected\): 3 at ([\d. ]+)", report).group(1).split()]
    assert cuts == pytest.approx([0.5, 2.5, 4.5], abs=0.05)
    assert "WARN: the first frame is black" in report
    assert "WARN: moov after mdat" in report and "WARN: colour is untagged" in report
    assert re.search(r"loudness: -\d+\.\d LUFS integrated", report)
    assert "WARN: size" not in report
    sheets = tmp_path / "video" / "checks" / "film"
    assert all((sheets / name).stat().st_size > 1000 for name in ("sheet.jpg", "phone.jpg", "cuts.jpg"))


@requires_ffmpeg
def test_the_frame_before_a_cut_is_the_outgoing_shot(tmp_path):
    script = _script("verify.md", tmp_path, "check.py")
    _film(tmp_path)
    _run([sys.executable, "-I", str(script), "src/film.mp4"], tmp_path)
    frames = tmp_path / "video" / "checks" / "film" / "cuts_frames"

    # Row one: 0.3 s before the 0.5 s cut and its last frame are black; its first frame is not.
    def mean_luma(name: str) -> float:
        out = _run(["ffmpeg", "-hide_banner", "-i", str(frames / name), "-vf", "signalstats,metadata=print",
                    "-f", "null", "-"], tmp_path).stderr
        return float(re.search(r"lavfi\.signalstats\.YAVG=([\d.]+)", out).group(1))

    assert mean_luma("001.png") < 40 < mean_luma("002.png")


def _words(path: Path, text: str, step: float = 0.36) -> None:
    words, t = [], 0.2
    for word in text.split():
        words.append({"text": word, "start": round(t, 2), "end": round(t + 0.3, 2)})
        t += step
    path.write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")


def test_captions_break_at_meaning_and_never_end_on_a_preposition(tmp_path):
    script = _script("captions.md", tmp_path, "captions.py")
    words = tmp_path / "words.json"
    _words(words, "Сегодня я покажу вам как за пять минут собрать ролик и не потратить ни рубля на монтаж")

    done = _run([sys.executable, "-I", str(script), str(words), "--words", "5"], tmp_path)

    assert done.returncode == 0, done.stderr
    cues = [line for line in (tmp_path / "words.srt").read_text(encoding="utf-8").splitlines()
            if line and not line[0].isdigit()]
    assert cues == ["Сегодня я покажу вам как", "за пять минут собрать ролик", "и не потратить ни рубля", "на монтаж"]
    assert "0 read faster than 17 characters a second" in done.stdout
    ass = (tmp_path / "words.ass").read_text(encoding="utf-8")
    assert "PlayResY: 1080" in ass and ass.count("Dialogue:") == 4


def test_whisper_json_and_karaoke_timing(tmp_path):
    script = _script("captions.md", tmp_path, "captions.py")
    words = [{"word": " Раз,", "start": 0.0, "end": 0.4}, {"word": " два", "start": 1.0, "end": 1.3},
             {"word": " три.", "start": 1.4, "end": 1.8}]
    path = tmp_path / "w.json"
    path.write_text(json.dumps({"segments": [{"words": words}]}, ensure_ascii=False), encoding="utf-8")

    done = _run([sys.executable, "-I", str(script), str(path), "--karaoke", "FFD400", "--video", "1080x1920"], tmp_path)

    assert done.returncode == 0, done.stderr
    ass = path.with_suffix(".ass").read_text(encoding="utf-8")
    # "Раз," ends its caption at the comma; "два" fills until "три" starts (0.4 s), not for its own 0.3 s.
    assert "{\\kf40}Раз," in ass and "{\\kf40}два {\\kf40}три." in ass
    # Sized by the short side, so a portrait caption is as large as a landscape one and fits across.
    assert "Style: Cap,Noto Sans,59,&H0000D4FF" in ass and ",672,1" in ass


@requires_ffmpeg
@pytest.mark.skipif(not _has_filter("subtitles"), reason="FFmpeg has no libass")
def test_burned_captions_show_on_the_frame_they_are_timed_for(tmp_path):
    script = _script("captions.md", tmp_path, "captions.py")
    words = tmp_path / "w.json"
    _words(words, "Субтитры видны", step=0.5)
    _run([sys.executable, "-I", str(script), str(words), "--video", "640x360", "--box"], tmp_path)
    _ffmpeg(tmp_path, "-f", "lavfi", "-i", "color=black:s=640x360:r=30:d=2", "-vf", "subtitles=w.ass",
            "-c:v", "libx264", "-threads", "2", "-pix_fmt", "yuv420p", "burned.mp4")

    def brightest_at(seconds: str) -> float:
        out = _run(["ffmpeg", "-hide_banner", "-i", "burned.mp4", "-ss", seconds, "-frames:v", "1",
                    "-vf", "signalstats,metadata=print", "-f", "null", "-"], tmp_path).stderr
        # Frames before an output-side seek are filtered too: the last value is the frame at the time.
        return float(re.findall(r"lavfi\.signalstats\.YMAX=([\d.]+)", out)[-1])

    # Before the first word the frame is plain black; while it is spoken the caption's white text is on it.
    assert brightest_at("0.05") < 40 < brightest_at("0.6")


@requires_ffmpeg
def test_the_loudness_script_lands_on_the_target(tmp_path):
    script = _script("sound.md", tmp_path, "loudness.py")
    _film(tmp_path)

    done = _run([sys.executable, "-I", str(script), "src/film.mp4", "out.mp4", "-14"], tmp_path)

    assert done.returncode == 0, done.stderr
    measured = _run(["ffmpeg", "-hide_banner", "-i", "out.mp4", "-af", "ebur128=peak=true", "-f", "null", "-"],
                    tmp_path).stderr
    loudness = float(re.findall(r"I:\s*(-?[\d.]+) LUFS", measured)[-1])
    assert loudness == pytest.approx(-14, abs=1)


@requires_ffmpeg
def test_the_ducking_graph_runs(tmp_path):
    graph = next(block for block in _blocks("sound.md", "") if "sidechaincompress" in block)
    graph = "[0:a]volume=0.8[voice];[1:a]volume=0.3[bed];" + " ".join(graph.split())

    _ffmpeg(tmp_path, "-f", "lavfi", "-i", "sine=f=220:d=3", "-f", "lavfi", "-i", "anoisesrc=d=3:c=pink",
            "-filter_complex", graph, "-map", "[mix]", "duck.wav")

    assert (tmp_path / "duck.wav").stat().st_size > 1000


def test_pack_breaks_phrases_at_half_second_pauses(tmp_path):
    script = _script("footage.md", tmp_path, "pack.py")
    path = tmp_path / "C0103.json"
    words = [{"word": "We", "start": 2.52, "end": 2.7}, {"word": "fixed", "start": 2.75, "end": 3.0},
             {"word": "this.", "start": 3.05, "end": 3.4}, {"word": "Next", "start": 4.0, "end": 4.3}]
    path.write_text(json.dumps({"segments": [{"words": words}]}), encoding="utf-8")

    done = _run([sys.executable, "-I", str(script), str(path)], tmp_path)

    assert done.stdout.splitlines() == ["## C0103", "  [0002.52-0003.40] We fixed this.", "  [0004.00-0004.30] Next"]


@requires_ffmpeg
@pytest.mark.skipif(shutil.which("bash") is None or shutil.which("awk") is None, reason="needs bash and awk")
def test_the_render_template_conforms_mixed_sources(tmp_path):
    footage, video = tmp_path / "footage", tmp_path / "video"
    footage.mkdir()
    video.mkdir()
    _ffmpeg(tmp_path, "-f", "lavfi", "-i", "testsrc2=s=360x640:r=29.97:d=16", "-f", "lavfi", "-i",
            "sine=f=300:d=16:sample_rate=44100", "-c:v", "libx264", "-threads", "2", "-c:a", "aac", "-shortest",
            "footage/a.mp4")
    _ffmpeg(tmp_path, "-f", "lavfi", "-i", "smptebars=s=640x360:r=25:d=8", "-f", "lavfi", "-i", "sine=f=500:d=8",
            "-c:v", "libx264", "-threads", "2", "-c:a", "aac", "-shortest", "footage/b.mp4")
    (video / "build").mkdir()
    _ffmpeg(tmp_path, "-f", "lavfi", "-i", "anoisesrc=d=8:c=brown:a=0.1:r=48000", "video/build/music.wav")
    script = next(iter(_blocks("ffmpeg.md", "bash")))
    (video / "render.sh").write_text(script, encoding="utf-8")
    _script("sound.md", tmp_path, "loudness.py")
    encoders = _script("ffmpeg.md", tmp_path, "encoders.py")
    assert _run([sys.executable, "-I", str(encoders)], tmp_path).returncode == 0
    (video / "preview.sh").write_text('MODE=preview\nsource "$(dirname "$0")/render.sh"\n', encoding="utf-8")
    (video / "graph.txt").write_text(
        "[0:v]format=yuv420p[v];\n[1:a]volume=0.3[m];\n[0:a][m]amix=inputs=2:duration=first:normalize=0[a]\n",
        encoding="utf-8")

    done = _run(["bash", "video/preview.sh"], tmp_path)

    assert done.returncode == 0, done.stderr
    out = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=width,height,r_frame_rate,"
                "sample_rate,color_space,color_primaries,color_transfer", "-of", "json",
                "video/out/film_preview.mp4"], tmp_path)
    info = json.loads(out.stdout)
    picture, sound = info["streams"]
    assert (picture["width"], picture["height"], picture["r_frame_rate"]) == (1280, 720, "30/1")
    # All three tags reach the file (output options alone leave two of them unknown).
    assert {picture[k] for k in ("color_space", "color_primaries", "color_transfer")} == {"bt709"}
    assert sound["sample_rate"] == "48000"
    assert float(info["format"]["duration"]) == pytest.approx(5.8, abs=0.05)
    # Frames land on the 30 fps grid: no millisecond rounding from a Matroska intermediate.
    pts = sorted(float(x) for x in _run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                         "packet=pts_time", "-of", "csv=p=0", "video/out/film_preview.mp4"],
                                        tmp_path).stdout.split())
    assert max(abs(b - a - 1 / 30) for a, b in zip(pts, pts[1:])) < 0.0005


@requires_ffmpeg
def test_encoders_leaves_an_encoder_that_works_on_this_machine(tmp_path):
    script = _script("ffmpeg.md", tmp_path, "encoders.py")

    done = _run([sys.executable, "-I", str(script)], tmp_path)

    assert done.returncode == 0, done.stderr
    chosen = dict(line.split("=", 1) for line in (tmp_path / "video" / "build" / "encoder.sh")
                  .read_text(encoding="utf-8").splitlines() if line)
    assert done.stdout.strip().endswith(f"chosen: {chosen['ENC_NAME'].strip(chr(34))}; written video/build/encoder.sh")
    args = chosen["ENC_PRE"].strip('"').split() + ["-f", "lavfi", "-i", "testsrc2=s=320x180:d=0.3", "-vf",
                                                   "format=yuv420p" + chosen["ENC_VF"].strip('"')]
    _ffmpeg(tmp_path, *args, *chosen["ENC_FINAL"].strip('"').split(), "-f", "null", "-")
    _ffmpeg(tmp_path, "-f", "lavfi", "-i", "testsrc2=s=320x180:d=0.3", *chosen["ENC_CPU_FINAL"].strip('"').split(),
            "-f", "null", "-")


def test_encoders_says_why_a_card_failed_in_words(tmp_path):
    import runpy

    reason = runpy.run_path(str(_script("ffmpeg.md", tmp_path, "encoders.py")), run_name="encoders")["reason"]

    assert "without \"gpu\": true" in reason("cuInit(0) failed -> CUDA_ERROR_NO_DEVICE: no CUDA-capable device")
    assert "older than this FFmpeg" in reason("Driver does not support the required nvenc API version. Required: 13.0")
    assert "libraries" in reason("Cannot load libcuda.so.1")
    assert "VAAPI" in reason("Device creation failed: -542398533.")
    assert "does not include" in reason("Unknown encoder 'h264_amf'")
    assert reason("something new\nlast line here\n") == "last line here"


@requires_ffmpeg
def test_the_colour_claim_holds_rgb_needs_the_bt709_matrix(tmp_path):
    _ffmpeg(tmp_path, "-f", "lavfi", "-i", "color=0xFF5A00:s=320x180:d=1", "-frames:v", "1", "-update", "1", "o.png")
    _ffmpeg(tmp_path, "-loop", "1", "-i", "o.png", "-t", "0.2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "def.mp4")
    _ffmpeg(tmp_path, "-loop", "1", "-i", "o.png", "-t", "0.2", "-vf",
            "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p", "-c:v", "libx264", "709.mp4")

    def green(name: str) -> int:
        _ffmpeg(tmp_path, "-i", name, "-frames:v", "1", "-vf", "scale=in_color_matrix=bt709:in_range=tv,format=rgb24",
                "-f", "rawvideo", f"{name}.rgb")
        return (tmp_path / f"{name}.rgb").read_bytes()[1]

    assert green("def.mp4") >= 96 and abs(green("709.mp4") - 0x5A) <= 5


@requires_ffmpeg
def test_three_crossfades_add_up_as_the_page_says(tmp_path):
    for i in range(3):
        _ffmpeg(tmp_path, "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=3", "-c:v", "libx264", "-threads", "2",
                "-pix_fmt", "yuv420p", f"c{i}.mp4")
    (tmp_path / "x.txt").write_text("[0:v][1:v]xfade=transition=fade:duration=0.5:offset=2.5[a];\n"
                                    "[a][2:v]xfade=transition=fade:duration=0.5:offset=5.0[v]\n", encoding="utf-8")

    _ffmpeg(tmp_path, "-i", "c0.mp4", "-i", "c1.mp4", "-i", "c2.mp4", "-/filter_complex", "x.txt", "-map", "[v]",
            "-c:v", "libx264", "-threads", "2", "x.mp4")

    duration = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", "x.mp4"],
                    tmp_path).stdout
    assert float(duration) == pytest.approx(8.0, abs=0.05)


@requires_ffmpeg
@pytest.mark.skipif(not _has_filter("zscale") or not _has_filter("tonemap"), reason="FFmpeg has no zscale")
def test_the_hdr_chain_runs_where_the_plain_one_fails(tmp_path):
    chain = next(line.strip() for block in _blocks("ffmpeg.md", "") for line in block.splitlines()
                 if line.strip().startswith("zscale="))
    _ffmpeg(tmp_path, "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=0.3", "-vf", "format=yuv420p10le",
            "-c:v", "ffv1", "hdr.mkv")

    _ffmpeg(tmp_path, "-i", "hdr.mkv", "-vf", chain, "-frames:v", "3", "-f", "null", "-")


@pytest.mark.skipif(not FFMPEG or sys.platform == "win32", reason="needs FFmpeg")
def test_the_pillow_recipe_draws_every_frame(tmp_path):
    pytest.importorskip("PIL")
    code = _blocks("motion.md", "python")
    assert len(code) == 1
    (tmp_path / "video" / "build").mkdir(parents=True)
    small = code[0].replace("W, H, FPS, N = 1920, 1080, 30, 90", "W, H, FPS, N = 320, 180, 30, 12")
    assert small != code[0]
    (tmp_path / "draw.py").write_text(small, encoding="utf-8")

    done = _run([sys.executable, "draw.py"], tmp_path)

    assert done.returncode == 0, done.stderr
    frames = _run(["ffprobe", "-v", "error", "-count_frames", "-show_entries", "stream=nb_read_frames", "-of",
                   "csv=p=0", "video/build/bar.mp4"], tmp_path).stdout
    assert int(frames) == 12
