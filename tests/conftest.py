"""Shared set-up: every test run gets its own settings folder, so nothing touches the user's real one."""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

_HOME = Path(tempfile.mkdtemp(prefix="roast-studio-tests-"))
os.environ["ROAST_STUDIO_HOME"] = str(_HOME)


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_HOME, ignore_errors=True)


@pytest.fixture()
def project(tmp_path):
    from studio.store import Project

    item = Project.create(tmp_path, "测试项目", source={"kind": "file", "path": ""})
    yield item
    item.close()


def cue(start, end, source="", target="", **more):
    return {"start": start, "end": end, "source": source, "target": target, **more}


@pytest.fixture(scope="session")
def tools():
    """ffmpeg and ffprobe when this computer has them; tests that need real media are skipped otherwise."""
    from studio import settings

    found = settings.autodetect()["settings"]
    ffmpeg, ffprobe = settings.tool(found, "ffmpeg"), settings.tool(found, "ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("这台电脑上没有找到 ffmpeg / ffprobe")
    return {"ffmpeg": ffmpeg, "ffprobe": ffprobe}


@pytest.fixture(scope="session")
def clip(tools, tmp_path_factory):
    """Four seconds of test picture with a beep from 1.0 s to 2.0 s, as H.264 + AAC in MP4."""
    target = tmp_path_factory.mktemp("media") / "短片.mp4"
    subprocess.run([tools["ffmpeg"], "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=4",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=4",
                    "-af", "volume='if(between(t,1,2),6,0)':eval=frame", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(target)], check=True)
    return target
