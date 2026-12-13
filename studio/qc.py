"""The automatic checks behind the "需要看看" list.

Rules are cheap and run on every change, so the list is always current. Each finding names one cue, says in one
sentence what looks wrong, and where possible carries a one-click fix. Findings never change a subtitle themselves.
"""

from __future__ import annotations

import re

from . import glossary
from .store import text_hash

KANA = re.compile(r"[぀-ゟ゠-ヺー-ヿ]")
DIGITS = re.compile(r"\d+")
HALLUCINATIONS = ("ご視聴ありがとうございました", "チャンネル登録", "最後までご視聴", "次回もお楽しみに", "字幕は", "おやすみなさい。おやすみなさい")
LEAKS = ("翻译：", "译文：", "以下是", "作为一个", "<|im_", "assistant", "抱歉，我")
KANJI_NUMBERS = "〇一二三四五六七八九十百千万"

# rule -> (severity, short label). error: wrong for sure; warn: worth a look; info: polish
RULES = {
    "untranslated": ("error", "没有译文"),
    "stale": ("warn", "原文改过，译文可能过期"),
    "kana_left": ("warn", "译文里还有日文假名"),
    "leak": ("error", "译文里混进了模型的话"),
    "same_as_source": ("warn", "译文和原文一样"),
    "length": ("warn", "译文长度和原文差得多"),
    "term": ("warn", "术语没有按词典翻"),
    "number": ("info", "数字和原文不一致"),
    "repeat": ("warn", "内容重复"),
    "low_confidence": ("warn", "识别把握不大"),
    "hallucination": ("warn", "可能是识别幻觉"),
    "no_speech": ("warn", "这段时间没有检测到人声"),
    "unheard": ("info", "后面有人声但没有字幕"),
    "overlap": ("error", "和下一条时间重叠"),
    "too_short": ("warn", "显示时间太短"),
    "too_long": ("info", "显示时间过长"),
    "too_fast": ("warn", "字多时间短，来不及看"),
    "long_line": ("info", "一条字幕超过两行"),
    "ai": ("warn", "AI 复查"),
}
MIN_DURATION = 500
UNHEARD = 1000                     # ms of detected voice without any subtitle that is worth pointing out
MAX_DURATION = 8000
MAX_CPS = 9.0                      # Chinese characters per second a viewer can follow


def _visible_length(text: str) -> int:
    return len(re.sub(r"[\s，。！？、；：,.!?;:…—「」『』（）()\[\]【】《》~～\-]", "", text))


def _speech_overlap(start: int, end: int, speech: list[list[int]]) -> int:
    return sum(max(0, min(end, right) - max(start, left)) for left, right in speech if right > start and left < end)


def check(cues: list[dict], *, terms: list[dict], speech: list[list[int]] | None = None, duration_ms: int = 0, style: dict | None = None,
          ai: dict[str, list[dict]] | None = None, dismissed: set[tuple[str, str]] | None = None, translating_done: bool = True) -> dict[str, list[dict]]:
    """Findings per cue id. `cues` must be in time order."""
    result: dict[str, list[dict]] = {}
    dismissed = dismissed or set()
    max_chars = float((style or {}).get("max_chars", 22))

    def add(cue: dict, rule: str, message: str, fix: str | None = None, suggestion: str = "") -> None:
        key = rule if rule != "ai" else "ai"
        if (cue["id"], key) in dismissed:
            return
        severity, label = RULES[rule]
        result.setdefault(cue["id"], []).append({"rule": rule, "severity": severity, "label": label, "message": message, "fix": fix, "suggestion": suggestion})

    for index, cue in enumerate(cues):
        source, target = cue["source"].strip(), cue["target"].strip()
        duration = cue["end"] - cue["start"]
        following = cues[index + 1] if index + 1 < len(cues) else None
        room = (following["start"] - cue["start"]) if following else MAX_DURATION

        # --- translation
        if source and not target:
            if translating_done:
                add(cue, "untranslated", "这一句还没有译文。", "translate")
        elif target:
            if cue.get("target_of") and source and cue["target_of"] != text_hash(source):
                add(cue, "stale", "原文在翻译之后改过，译文可能对不上了。", "translate")
            if any(mark in target for mark in LEAKS):
                add(cue, "leak", "译文里出现了不属于字幕的话，可能是模型的说明文字。", "translate")
            kana = KANA.findall(target)
            if len(kana) >= 2 and not any(term["target"] and KANA.search(term["target"]) and term["target"] in target for term in terms):
                add(cue, "kana_left", f"译文里还留着日文假名（{''.join(kana[:6])}…）。", "translate")
            if source and target == source and KANA.search(source):
                add(cue, "same_as_source", "译文和日文原文完全一样。", "translate")
            source_len, target_len = _visible_length(source), _visible_length(target)
            if source_len >= 12 and target_len < source_len * 0.2:
                add(cue, "length", f"原文 {source_len} 字，译文只有 {target_len} 字，可能漏译。", "translate")
            elif source_len >= 4 and target_len > max(14, source_len * 2.5):
                add(cue, "length", f"原文 {source_len} 字，译文有 {target_len} 字，可能加了原文没有的内容。", "translate")
            for term in glossary.terms_in(source, terms):
                options = [option.strip() for option in re.split(r"[/／|｜]", term["target"]) if option.strip()]
                if options and not any(option in target for option in options):
                    add(cue, "term", f"原文有“{term['source']}”，词典译作“{term['target']}”，译文里没有。", "translate")
            source_numbers, target_numbers = set(DIGITS.findall(source)), set(DIGITS.findall(target))
            if source_numbers and not any(ch in source for ch in KANJI_NUMBERS[1:]) and not source_numbers <= target_numbers and not any(ch in target for ch in KANJI_NUMBERS):
                add(cue, "number", f"原文的数字 {'、'.join(sorted(source_numbers - target_numbers))} 没有出现在译文里。")
            rows = sum(max(1, -(-len(line) // int(max_chars))) for line in target.split("\n") if line.strip())
            if rows > 2:
                add(cue, "long_line", "这条字幕会占三行以上，考虑拆成两条。", "split")
            visible = _visible_length(target)
            if visible >= 4 and duration > 0 and visible / (duration / 1000) > MAX_CPS:
                needed = int(visible / MAX_CPS * 1000)
                add(cue, "too_fast", f"{visible} 个字只显示 {duration / 1000:.1f} 秒，大约需要 {needed / 1000:.1f} 秒。", "extend" if room - 80 > duration else None)

        # --- recognition
        asr = cue.get("asr") or {}
        if cue.get("source_by") == "asr" and source:
            if any(phrase in source for phrase in HALLUCINATIONS):
                add(cue, "hallucination", "这是识别模型常见的幻觉句式，请听一下这里是否真的有这句话。", "rerecognize")
            elif (asr.get("prob") is not None and asr["prob"] < 0.6) or (asr.get("logprob") is not None and asr["logprob"] < -1.0):
                add(cue, "low_confidence", "识别模型对这一句把握不大，建议听一下。", "rerecognize")
            if speech is not None and duration > 300 and _speech_overlap(cue["start"], cue["end"], speech) < duration * 0.2:
                add(cue, "no_speech", "这段时间里几乎没有检测到人声，可能是幻觉或时间不对。", "rerecognize")
        previous = cues[index - 1] if index else None
        if previous and source and source == previous["source"].strip() and index >= 2 and cues[index - 2]["source"].strip() == source:
            add(cue, "repeat", "连续三条以上内容相同，可能是识别卡住重复了。", "rerecognize")

        # --- timing
        if following and cue["end"] > following["start"] + 1:
            add(cue, "overlap", f"和下一条重叠了 {(cue['end'] - following['start']) / 1000:.2f} 秒。", "trim")
        if duration < MIN_DURATION and (source or target):
            add(cue, "too_short", f"只显示 {duration / 1000:.2f} 秒。", "extend" if room - 80 > duration else None)
        elif duration > MAX_DURATION:
            add(cue, "too_long", f"显示了 {duration / 1000:.1f} 秒，考虑拆开。", "split")

        # --- a voice nobody wrote down: between this cue and the next (for the first cue, also before it)
        if speech and cue.get("source_by") == "asr":
            windows = [(cue["end"], following["start"] if following else duration_ms or cue["end"])] + ([(0, cue["start"])] if index == 0 else [])
            for left, right in windows:
                # (the edge of the voice of a neighbouring cue does not count: only stretches of their own)
                missed = sum(part for part in (min(right, end) - max(left, start) for start, end in speech if end > left and start < right) if part >= 300)
                if missed >= UNHEARD:
                    where = "这句之前" if right <= cue["start"] else "这句之后"
                    add(cue, "unheard", f"{where}有大约 {missed / 1000:.1f} 秒听得到人声但没有字幕：可能漏了一句，也可能是别的语言或背景里的人声。")

        # --- stored AI findings, valid only while the text they were made for is unchanged
        for finding in (ai or {}).get(cue["id"], []):
            if finding.get("of") in ("", text_hash(source + "\n" + target)):
                add(cue, "ai", finding["message"], "apply" if finding.get("suggestion") else None, finding.get("suggestion", ""))
    return result


def fix_ops(cue: dict, following: dict | None, fix: str) -> list[dict]:
    """The cue operations behind a timing quick-fix. Text fixes (translate, rerecognize) are jobs, not handled here."""
    if fix == "trim" and following:
        return [{"op": "set", "id": cue["id"], "fields": {"end": max(cue["start"] + 100, following["start"] - 40)}}]
    if fix == "extend":
        visible = _visible_length(cue["target"])
        wanted = max(MIN_DURATION + 300, int(visible / MAX_CPS * 1000) + 100)
        limit = (following["start"] - 40) if following else cue["start"] + wanted
        return [{"op": "set", "id": cue["id"], "fields": {"end": max(cue["end"], min(limit, cue["start"] + wanted))}}]
    return []


def summary(findings: dict[str, list[dict]]) -> dict:
    counts = {"error": 0, "warn": 0, "info": 0}
    for items in findings.values():
        for item in items:
            counts[item["severity"]] += 1
    return {**counts, "cues": len(findings)}
