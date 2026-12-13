"""The time base (zero = first picture shown), the preview decision, and real FFmpeg runs on a tiny clip."""

import subprocess

import numpy as np
import pytest

from studio import export, media


def info(**changes):
    base = {"path": "片.mp4", "format_start": 0.0, "zero": 0.0, "duration_ms": 60000,
            "video": {"index": 0, "codec": "h264", "pix_fmt": "yuv420p", "fps": 30.0, "rotation": 0, "height": 720, "width": 1280},
            "audio": [{"index": 1, "codec": "aac", "start": 0.0, "language": "", "default": True}]}
    video = {**base["video"], **changes.pop("video", {})} if changes.get("video", {}) is not None else None
    changes.pop("video", None)
    return {**base, "video": video, **changes}


def mode(item, audio=1):
    return media.preview_plan(item, audio)["mode"]


def test_ordinary_mp4_plays_as_it_is():
    assert mode(info()) == "direct"
    assert mode(info(path="片.webm", video={"codec": "vp9"}, audio=[{"index": 1, "codec": "opus", "start": 0.0}])) == "direct"


def test_h264_in_another_container_is_only_repacked():
    assert mode(info(path="片.mkv")) == "remux"
    assert mode(info(path="片.flv")) == "remux"


def test_what_the_player_cannot_show_gets_a_lighter_copy():
    assert mode(info(path="片.mkv", video={"codec": "hevc"})) == "transcode"
    assert mode(info(video={"pix_fmt": "yuv420p10le"})) == "transcode"
    assert mode(info(audio=[{"index": 1, "codec": "ac3", "start": 0.0}])) == "transcode"
    assert mode(info(video={"rotation": 90})) == "transcode"
    assert mode(info(video={"height": 2160})) == "transcode"
    assert mode(info(video=None)) == "transcode"


def test_a_file_whose_picture_and_sound_start_apart_is_rebuilt_on_one_clock():
    assert mode(info(zero=0.021)) == "transcode"                                       # picture starts later than the file
    assert mode(info(audio=[{"index": 1, "codec": "aac", "start": 0.5}])) == "transcode"   # sound starts later than the picture
    assert mode(info(zero=0.004)) == "direct"                                          # well inside one frame


def test_a_second_audio_track_needs_its_own_copy():
    tracks = [{"index": 1, "codec": "aac", "start": 0.0}, {"index": 2, "codec": "aac", "start": 0.0}]
    assert mode(info(audio=tracks), audio=1) == "direct"
    assert mode(info(audio=tracks), audio=2) == "remux"


def test_audio_is_lined_up_with_the_first_picture():
    early = info(zero=7.5, format_start=7.458, audio=[{"index": 1, "codec": "opus", "start": 7.458}])
    late = info(audio=[{"index": 1, "codec": "aac", "start": 0.3}])
    assert media.audio_align_filters(early, 1) == ["atrim=start=0.042000", "asetpts=PTS-STARTPTS"]
    assert media.audio_align_filters(late, 1) == ["aresample=async=1:first_pts=0"]
    assert media.audio_align_filters(info(video=None), 1) == []


def test_burned_subtitles_are_shifted_by_the_gap_between_file_start_and_first_picture():
    assert export._burn_shift_ms(info()) == 0
    assert export._burn_shift_ms(info(zero=7.5, format_start=7.458)) == 42
    assert export._burn_shift_ms(info(video=None, zero=3.0)) == 0


def test_japanese_track_is_chosen_for_recognition():
    tracks = [{"index": 1, "language": "eng", "default": True}, {"index": 2, "language": "jpn", "default": False}]
    assert media.default_audio({"audio": tracks}) == 2
    assert media.default_audio({"audio": tracks[:1]}) == 1
    assert media.default_audio({"audio": [{"index": 3, "language": "", "default": False}]}) == 3
    assert media.default_audio({"audio": []}) is None


# ---- real FFmpeg (skipped on a computer without it)

def test_probe_reads_the_clip(tools, clip):
    found = media.probe(tools["ffprobe"], clip)
    assert found["video"]["codec"] == "h264" and (found["video"]["width"], found["video"]["height"]) == (320, 180)
    assert found["audio"][0]["codec"] == "aac" and abs(found["duration_ms"] - 4000) <= 60
    assert media.preview_plan(found, media.default_audio(found))["mode"] == "direct"


def test_probe_explains_a_file_that_is_not_media(tools, tmp_path):
    bad = tmp_path / "不是视频.mp4"
    bad.write_text("hello", encoding="utf-8")
    with pytest.raises(media.MediaError):
        media.probe(tools["ffprobe"], bad)


def test_extracted_audio_and_waveform_show_the_beep_where_it_is(tools, clip, tmp_path):
    found = media.probe(tools["ffprobe"], clip)
    wav, peaks_file = tmp_path / "audio.wav", tmp_path / "peaks.u8"
    seen = []
    media.extract_audio(tools["ffmpeg"], found, media.default_audio(found), wav, on_progress=seen.append)
    media.make_peaks(wav, peaks_file)
    peaks = np.frombuffer(peaks_file.read_bytes(), dtype=np.uint8)
    loud = np.nonzero(peaks > 40)[0]
    assert abs(media.wav_duration_ms(wav) - 4000) <= 60 and abs(len(peaks) - 400) <= 6
    assert abs(loud[0] * 10 - 1000) <= 30 and abs(loud[-1] * 10 - 2000) <= 30        # the beep runs from 1.0 s to 2.0 s
    assert not (tmp_path / "audio.part.wav").exists()
    assert len(media.read_wav(wav, 1000, 1500)) == 8000


def test_a_late_starting_picture_still_gives_audio_on_the_pictures_clock(tools, clip, tmp_path):
    """The same clip with every timestamp moved by 7.5 s and the sound starting 0.3 s before the picture."""
    shifted = tmp_path / "偏移.mkv"
    subprocess.run([tools["ffmpeg"], "-v", "error", "-y", "-itsoffset", "7.8", "-i", str(clip), "-itsoffset", "7.5", "-i", str(clip),
                    "-map", "0:v", "-map", "1:a", "-c", "copy", str(shifted)], check=True)
    found = media.probe(tools["ffprobe"], shifted)
    assert found["zero"] == pytest.approx(7.8, abs=0.05) and found["audio"][0]["start"] == pytest.approx(7.5, abs=0.05)
    assert abs(found["duration_ms"] - 4000) <= 80          # the length of the content, not the timestamp of its end
    wav, peaks_file = tmp_path / "audio.wav", tmp_path / "peaks.u8"
    media.extract_audio(tools["ffmpeg"], found, found["audio"][0]["index"], wav)
    media.make_peaks(wav, peaks_file)
    loud = np.nonzero(np.frombuffer(peaks_file.read_bytes(), dtype=np.uint8) > 40)[0]
    # in the file the beep sounds 0.3 s before the picture that shows second 1; on the picture's clock that is 0.7 s
    assert abs(loud[0] * 10 - 700) <= 40


def test_stopping_ffmpeg_ends_it_and_leaves_no_half_file(tools, clip, tmp_path):
    import threading

    cancel, target = threading.Event(), tmp_path / "preview.mp4"
    found = media.probe(tools["ffprobe"], clip)
    cancel.set()
    with pytest.raises(media.Cancelled):
        media.make_preview(tools["ffmpeg"], found, found["audio"][0]["index"], target, {"mode": "transcode"}, cancel=cancel)
    assert not target.exists() and not list(tmp_path.glob("*.part.*"))
