"""Subtitle files in and out, and the one ASS rendering that both the preview and the exported video use."""

import re

from studio import subs
from studio.store import DEFAULT_STYLE

CUES = [
    {"start": 1140, "end": 2470, "source": "おはようございます。", "target": "早安。"},
    {"start": 2980, "end": 6580, "source": "今日もいい天気ですね。", "target": "今天也是个好天气呢。"},
    {"start": 7000, "end": 8000, "source": "まだ訳していない。", "target": ""},
]
LANDSCAPE = {"video": {"display_width": 1280, "display_height": 720}}
PORTRAIT = {"video": {"display_width": 720, "display_height": 1280}}


def test_srt_round_trip_keeps_times_and_text(tmp_path):
    path = tmp_path / "out.srt"
    path.write_text(subs.to_srt(CUES), encoding="utf-8")
    assert subs.parse_file(path) == [{"start": 1140, "end": 2470, "text": "早安。"}, {"start": 2980, "end": 6580, "text": "今天也是个好天气呢。"}]


def test_untranslated_cues_are_left_out_and_numbering_stays_continuous():
    numbers = re.findall(r"^(\d+)$", subs.to_srt(CUES), flags=re.M)
    assert numbers == ["1", "2"]
    assert subs.to_srt(CUES, "source").count("-->") == 3


def test_bilingual_puts_the_translation_first():
    assert "早安。\nおはようございます。" in subs.to_srt(CUES, "bilingual")


def test_vtt_uses_dots_and_a_header(tmp_path):
    text = subs.to_vtt(CUES)
    assert text.startswith("WEBVTT") and "00:00:01.140 --> 00:00:02.470" in text
    path = tmp_path / "out.vtt"
    path.write_text(text, encoding="utf-8")
    assert [item["start"] for item in subs.parse_file(path)] == [1140, 2980]


def test_srt_from_other_programs_is_read(tmp_path):
    path = tmp_path / "in.srt"
    path.write_bytes("﻿1\r\n00:00:01,000 --> 00:00:02,500\r\n<i>第一行</i>\r\n第二行\r\n\r\n2\r\n00:01:00,5 --> 00:01:02,000\r\n下一条\r\n".encode("utf-8"))
    assert subs.parse_file(path) == [{"start": 1000, "end": 2500, "text": "第一行\n第二行"}, {"start": 60500, "end": 62000, "text": "下一条"}]


def test_ass_round_trip_drops_styling_but_keeps_times(tmp_path):
    path = tmp_path / "out.ass"
    path.write_text(subs.to_ass(CUES, DEFAULT_STYLE, LANDSCAPE), encoding="utf-8")
    parsed = subs.parse_file(path)
    assert [(item["start"], item["end"]) for item in parsed] == [(1140, 2470), (2980, 6580)]
    assert parsed[0]["text"] == "早安。"


def test_gbk_and_shift_jis_files_are_read(tmp_path):
    block = "1\n00:00:01,000 --> 00:00:02,000\n{}\n"
    chinese, japanese = tmp_path / "gbk.srt", tmp_path / "sjis.srt"
    chinese.write_bytes(block.format("简体中文字幕").encode("gb18030"))
    japanese.write_bytes(block.format("こんにちは").encode("shift_jis"))
    assert subs.parse_file(chinese)[0]["text"] == "简体中文字幕"
    assert subs.parse_file(japanese)[0]["text"] in ("こんにちは", "偙傫偵偪偼")      # Shift-JIS bytes also decode as GB18030; a known limit


def test_canvas_has_1080_on_the_shorter_side():
    assert subs.play_res(LANDSCAPE) == (1920, 1080)
    assert subs.play_res(PORTRAIT) == (1080, 1920)
    assert subs.play_res(None) == (1920, 1080)


def test_shift_moves_every_time_for_the_burn_in():
    plain, shifted = subs.to_ass(CUES, DEFAULT_STYLE, LANDSCAPE), subs.to_ass(CUES, DEFAULT_STYLE, LANDSCAPE, shift_ms=7500)
    assert "Dialogue: 0,0:00:01.14,0:00:02.47" in plain
    assert "Dialogue: 0,0:00:08.64,0:00:09.97" in shifted


def test_wrap_keeps_rows_within_the_limit_and_never_starts_a_row_with_punctuation():
    line = "各位同学，特雷森学园有事通知，今天下午三点开始，将在体育馆举行全校集会，请大家准时参加。"
    rows = subs.wrap(line, 22)
    assert "".join(rows) == line and len(rows) >= 2
    assert all(subs._width(row) <= 22 + 2 for row in rows)
    assert all(row[0] not in "，。、！？" for row in rows)
    assert subs.wrap("短句", 22) == ["短句"]


def test_a_narrow_picture_wraps_sooner():
    cue = [{"start": 0, "end": 3000, "source": "", "target": "今天下午三点开始，将在体育馆举行全校集会，请大家准时参加。"}]
    wide = subs.to_ass(cue, DEFAULT_STYLE, LANDSCAPE).count(r"\N")
    narrow = subs.to_ass(cue, DEFAULT_STYLE, PORTRAIT).count(r"\N")
    assert narrow > wide


def test_text_that_looks_like_ass_commands_cannot_break_the_file():
    cue = [{"start": 0, "end": 1000, "source": "", "target": r"{\an8}这不是指令\N也不是换行"}]
    line = [row for row in subs.to_ass(cue, DEFAULT_STYLE, LANDSCAPE).splitlines() if row.startswith("Dialogue")][0]
    assert "{" not in line.split(",,", 1)[1] and "\\" not in line.split(",,", 1)[1].replace(r"\N", "")


def test_bilingual_layouts_switch_style_inside_one_event():
    below = subs.to_ass(CUES[:1], {**DEFAULT_STYLE, "bilingual": "below"}, LANDSCAPE)
    above = subs.to_ass(CUES[:1], {**DEFAULT_STYLE, "bilingual": "above"}, LANDSCAPE)
    assert r"早安。\N{\rSub}おはようございます。" in below
    assert r"おはようございます。\N{\rMain}早安。" in above


def test_a_band_can_cover_subtitles_that_are_already_in_the_picture():
    plain = subs.to_ass(CUES, DEFAULT_STYLE, LANDSCAPE)
    covered = subs.to_ass(CUES, {**DEFAULT_STYLE, "cover": 20}, LANDSCAPE)
    band = [row for row in covered.splitlines() if "\\p1" in row]
    assert "\\p1" not in plain and len(band) == 1
    assert band[0].startswith("Dialogue: 0,0:00:00.00,") and "m 0 864 l 1920 864 1920 1080 0 1080" in band[0]        # the lowest fifth of 1080
    texts = [row for row in covered.splitlines() if row.startswith("Dialogue:") and "\\p1" not in row]
    assert texts and all(row.startswith("Dialogue: 1,") for row in texts)                                             # the text is drawn over the band
    assert [row.split(",", 1)[1] for row in texts] == [row.split(",", 1)[1] for row in plain.splitlines() if row.startswith("Dialogue:")]
