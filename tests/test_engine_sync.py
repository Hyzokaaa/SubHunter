"""sync.start against real ffmpeg (and alass when present). Runs where the
engine reports sync support: the packaged build with its bundled tools, or a
machine with ffmpeg on PATH. SUBHUNTER_TEST_FFMPEG points at an ffmpeg to
build the sample video with (default: PATH)."""
import os
import shutil
import subprocess

import pytest

from conftest import EngineProcess, engine_command


def srt(lines, shift=0.0):
    def ts(t):
        ms = int(round(t * 1000))
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"
    out = []
    for i, (start, text) in enumerate(lines, 1):
        out.append(f"{i}\n{ts(start + shift)} --> {ts(start + shift + 1.2)}\n{text}\n")
    return "\n".join(out)


LINES = [(1.0 + 2.3 * i + (0.4 if i % 3 == 0 else 0.0), f"Line {i}") for i in range(24)]


@pytest.fixture
def real_engine():
    e = EngineProcess(engine_command(), fake=False)
    e.seen = []
    info = e.result("initialize", {"protocolVersion": 1, "client": "tests", "providers": ["opensubtitles"]})
    if not info["capabilities"]["sync"]:
        e.close()
        pytest.skip("engine has no ffmpeg here")
    yield e
    e.close()


def test_sync_against_an_embedded_track(real_engine, tmp_path):
    ffmpeg = os.environ.get("SUBHUNTER_TEST_FFMPEG") or shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("no ffmpeg to build the sample video")
    reference = tmp_path / "reference.srt"
    reference.write_text(srt(LINES), encoding="utf-8")
    video = tmp_path / "sample.mkv"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=size=160x90:rate=10:duration=60",
                    "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-i", str(reference),
                    "-t", "60", "-map", "0", "-map", "1", "-map", "2", "-c:v", "mpeg4", "-c:a", "aac",
                    "-c:s", "srt", str(video)], check=True, timeout=120)
    shifted = tmp_path / "download.srt"
    shifted.write_text(srt(LINES, shift=2.0), encoding="utf-8")
    output = tmp_path / "download.synced.srt"

    sync_id = real_engine.result("sync.start", {"videoPath": str(video), "subtitlePath": str(shifted),
                                                "outputPath": str(output), "useAudio": False})["syncId"]
    done = real_engine.wait_for("sync.done", lambda p: p["syncId"] == sync_id, timeout=120)
    assert done["result"] == "synced", done
    assert done["path"] == str(output)
    first = output.read_text(encoding="utf-8").split("\n")[1]
    assert first.startswith("00:00:01,"), first  # back where the reference has it
