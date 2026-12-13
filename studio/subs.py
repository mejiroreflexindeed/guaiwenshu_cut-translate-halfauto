"""Subtitle text formats and the one ASS renderer.

The same `to_ass` output feeds the preview (libass in the page) and the final burn-in (libass in FFmpeg), and line
breaks are decided here rather than by either renderer, so what is previewed is what gets exported.
"""

from __future__ import annotations

import math
import re
import sys
import unicodedata
from pathlib import Path

TIME = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[,.](\d{1,3})")
BREAK_AFTER = "，。！？、；：,.!?;:…—）」』】》 "
NO_LINE_START = "，。！？、；：,.!?;:…）」』】》"


def _ms(match: re.Match) -> int:
    hours, minutes, seconds, fraction = match.groups()
    return ((int(hours or 0) * 60 + int(minutes)) * 60 + int(seconds)) * 1000 + int(fraction.ljust(3, "0"))


def clock(ms: int, *, comma: bool = True) -> str:
    ms = max(0, int(ms))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}{',' if comma else '.'}{ms % 1000:03d}"


def ass_clock(ms: int) -> str:
    cs = max(0, int(round(ms / 10)))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def parse_file(path: Path) -> list[dict]:
    """Read SRT, WebVTT or ASS/SSA into [{start, end, text}] (styling is dropped, line breaks are kept)."""
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-16", "gb18030", "shift_jis"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeError:
            continue
    else:
        text = raw.decode("utf-8", "replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    cues = []
    if path.suffix.lower() in (".ass", ".ssa") or "[Events]" in text:
        for line in text.split("\n"):
            if not line.startswith("Dialogue:"):
                continue
            parts = line.split(":", 1)[1].split(",", 9)
            if len(parts) < 10:
                continue
            start, end = TIME.search(parts[1]), TIME.search(parts[2])
            if not start or not end or r"\p1" in parts[9]:
                continue
            body = re.sub(r"\{[^}]*\}", "", parts[9]).replace(r"\N", "\n").replace(r"\n", "\n").replace(r"\h", " ").strip()
            if body:
                cues.append({"start": _ms(start), "end": _ms(end), "text": body})
    else:
        for block in re.split(r"\n\s*\n", text):
            lines = [line for line in block.split("\n") if line.strip()]
            for index, line in enumerate(lines):
                if "-->" in line:
                    times = TIME.findall(line)
                    found = list(TIME.finditer(line))
                    if len(found) >= 2:
                        body = "\n".join(re.sub(r"</?[a-zA-Z][^>]*>", "", item) for item in lines[index + 1:]).strip()
                        if body:
                            cues.append({"start": _ms(found[0]), "end": _ms(found[1]), "text": body})
                    del times
                    break
    return sorted(cues, key=lambda cue: (cue["start"], cue["end"]))


def cue_text(cue: dict, mode: str) -> str:
    """What one cue shows: the translation, the original, or both (translation first)."""
    target, source = cue.get("target", "").strip(), cue.get("source", "").strip()
    if mode == "source":
        return source
    if mode == "bilingual":
        return "\n".join(part for part in (target, source) if part)
    return target


def to_srt(cues: list[dict], mode: str = "target") -> str:
    blocks, number = [], 0
    for cue in cues:
        text = cue_text(cue, mode)
        if text:
            number += 1
            blocks.append(f"{number}\n{clock(cue['start'])} --> {clock(cue['end'])}\n{text}\n")
    return "\n".join(blocks)


def to_vtt(cues: list[dict], mode: str = "target") -> str:
    blocks = ["WEBVTT\n"]
    for cue in cues:
        text = cue_text(cue, mode)
        if text:
            blocks.append(f"{clock(cue['start'], comma=False)} --> {clock(cue['end'], comma=False)}\n{text}\n")
    return "\n".join(blocks)


# --------------------------------------------------------------------------- ASS

def _width(text: str) -> float:
    return sum(1.0 if unicodedata.east_asian_width(ch) in "WFA" else 0.55 for ch in text)


def wrap(line: str, max_chars: float) -> list[str]:
    """Break one line into balanced rows no wider than `max_chars` full-width characters, preferring punctuation."""
    total = _width(line)
    if total <= max_chars or max_chars <= 4:
        return [line]
    rows = math.ceil(total / max_chars)
    goal, result, current, width = total / rows, [], "", 0.0
    for index, ch in enumerate(line):
        current += ch
        width += _width(ch)
        rest = line[index + 1:]
        if not rest or len(result) == rows - 1:
            continue
        nice = ch in BREAK_AFTER and width >= goal - 4
        forced = width >= min(max_chars, goal + 2)
        if (nice or forced) and rest[0] not in NO_LINE_START:
            result.append(current.strip())
            current, width = "", 0.0
    if current.strip():
        result.append(current.strip())
    return result


def _ass_text(text: str, max_chars: float) -> str:
    rows = []
    for line in text.split("\n"):
        line = line.strip().replace("\\", "＼").replace("{", "｛").replace("}", "｝")
        if line:
            rows += wrap(line, max_chars)
    return r"\N".join(rows)


def _colour(value: str, alpha: int = 0) -> str:
    value = value.lstrip("#")
    red, green, blue = (int(value[i:i + 2], 16) for i in (0, 2, 4))
    return f"&H{alpha:02X}{blue:02X}{green:02X}{red:02X}"


def play_res(media: dict | None) -> tuple[int, int]:
    """ASS canvas: the shorter side is always 1080, so one style looks the same on any resolution or orientation."""
    video = (media or {}).get("video") or {}
    width, height = video.get("display_width") or 1920, video.get("display_height") or 1080
    scale = 1080 / min(width, height)
    return int(round(width * scale)), int(round(height * scale))


def to_ass(cues: list[dict], style: dict, media: dict | None, *, shift_ms: int = 0, mode: str | None = None) -> str:
    res_x, res_y = play_res(media)
    bilingual = mode or style.get("bilingual", "none")
    bold = -1 if style.get("bold") else 0
    main_size = int(style["size"])
    sub_size = max(12, int(round(main_size * float(style.get("source_scale", 0.62)))))
    width_scale = res_x / 1920                      # a narrower picture fits fewer characters per row
    max_main = max(6.0, float(style.get("max_chars", 22)) * width_scale * 58 / max(main_size, 1))
    max_sub = max_main * main_size / sub_size

    def style_line(name: str, size: int, colour: str) -> str:
        return (f"Style: {name},{style['font']},{size},{_colour(colour)},&H000000FF,{_colour(style['outline_color'])},&H80000000,{bold},0,0,0,100,100,0,0,1,"
                f"{float(style['outline']):g},{float(style.get('shadow', 0)):g},2,40,40,{int(style['margin_v'])},1")
    lines = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {res_x}", f"PlayResY: {res_y}", "WrapStyle: 2", "ScaledBorderAndShadow: yes",
             "YCbCr Matrix: None", "", "[V4+ Styles]",
             "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, "
             "Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
             style_line("Main", main_size, style["color"]), style_line("Sub", sub_size, style.get("source_color", "#E8E8E8")), "", "[Events]",
             "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    cover = min(60.0, max(0.0, float(style.get("cover") or 0)))
    layer = 1 if cover else 0
    if cover:
        # the picture already carries subtitles: a band over the bottom of every frame hides them, ours go on top of it
        last = max([int((media or {}).get("duration_ms") or 0)] + [cue["end"] for cue in cues]) + shift_ms + 1000
        top, band = int(round(res_y * (1 - cover / 100))), _colour(style.get("cover_color") or "#101010")[4:]
        lines.append(f"Dialogue: 0,{ass_clock(0)},{ass_clock(last)},Main,,0,0,0,,"
                     f"{{\\an7\\pos(0,0)\\bord0\\shad0\\1c&H{band}&\\p1}}m 0 {top} l {res_x} {top} {res_x} {res_y} 0 {res_y}{{\\p0}}")
    for cue in cues:
        target, source = _ass_text(cue.get("target", ""), max_main), _ass_text(cue.get("source", ""), max_sub)
        if bilingual == "source":
            text, first = source, "Sub"
        elif bilingual == "below" and target and source:
            text, first = target + r"\N{\rSub}" + source, "Main"
        elif bilingual == "above" and target and source:
            text, first = source + r"\N{\rMain}" + target, "Sub"
        else:
            text, first = target, "Main"
        if text:
            lines.append(f"Dialogue: {layer},{ass_clock(cue['start'] + shift_ms)},{ass_clock(cue['end'] + shift_ms)},{first},,0,0,0,,{text}")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- fonts installed on this computer

STYLE_WORDS = {"bold", "italic", "light", "semibold", "semilight", "black", "medium", "regular", "thin", "extralight", "heavy", "demibold",
               "oblique", "condensed", "extrabold", "demi", "ultralight", "normal", "book"}
FONT_LABELS = {"Microsoft YaHei": "微软雅黑", "SimHei": "黑体", "SimSun": "宋体", "KaiTi": "楷体", "FangSong": "仿宋", "DengXian": "等线",
               "Microsoft JhengHei": "微软正黑体", "Source Han Sans SC": "思源黑体", "Source Han Serif SC": "思源宋体", "Noto Sans SC": "Noto Sans SC",
               "Yu Gothic": "游ゴシック", "Meiryo": "Meiryo", "MS Gothic": "MS ゴシック", "Microsoft YaHei UI": "微软雅黑 UI"}
_fonts: dict[str, list[tuple[str, str]]] | None = None


def _installed() -> dict[str, list[tuple[str, str]]]:
    """family (lower case) -> [(style words, file path)] from the Windows font registry."""
    global _fonts
    if _fonts is not None:
        return _fonts
    _fonts = {}
    if sys.platform != "win32":
        return _fonts
    import os
    import winreg
    system_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            key = winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts")
        except OSError:
            continue
        index = 0
        while True:
            try:
                name, value, _ = winreg.EnumValue(key, index)
            except OSError:
                break
            index += 1
            path = Path(value) if os.path.isabs(str(value)) else system_dir / str(value)
            if path.suffix.lower() not in (".ttf", ".ttc", ".otf", ".otc") or not path.is_file():
                continue
            for full in re.sub(r"\s*\((TrueType|OpenType)\)\s*$", "", name).split(" & "):
                words = full.split()
                style = []
                while len(words) > 1 and words[-1].lower() in STYLE_WORDS:
                    style.insert(0, words.pop().lower())
                _fonts.setdefault(" ".join(words).lower(), []).append((" ".join(style), str(path)))
    return _fonts


def font_families() -> list[dict]:
    """Families the style panel offers, Chinese-capable ones first."""
    known = [name for name in FONT_LABELS if name.lower() in _installed()]
    names = {family: next((label for label in FONT_LABELS if label.lower() == family), None) for family in _installed()}
    others = sorted(family.title() if original is None else original for family, original in names.items() if original not in known)
    return [{"name": name, "label": FONT_LABELS[name]} for name in known] + [{"name": name, "label": name} for name in others]


def font_files(family: str, *, bold: bool) -> list[str]:
    """Files to hand to the preview so it draws with the very font the final render will pick."""
    entries = _installed().get(family.lower(), [])
    wanted = ["", "regular", "normal"] + (["bold"] if bold else [])
    files = [path for style, path in entries if style in wanted]
    return list(dict.fromkeys(files or [path for _, path in entries[:1]]))
