"""Conservative Japanese spelling corrections using an already matched OCR page."""
from __future__ import annotations

import importlib.metadata
import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache


# Each replacement has to be present in the corresponding OCR evidence. The longer
# contexts for ambiguous readings keep ordinary names and words intact.
AUDITED_VARIANTS = (
    ("里野ダイヤモンド", "サトノダイヤモンド"),
    ("目白ある団", "メジロアルダン"),
    ("ある団もファインも", "アルダンもファインも"),
    ("ご霊場", "御令嬢"),
    ("不死穴", "節穴"),
    ("定戦監視団", "停戦監視団"),
    ("書類上の制裁", "書類上の正妻"),
    ("辰菜さん", "たづなさん"),
    ("王族の松江", "王族の末裔"),
    ("身の白金", "身代金"),
)
_WORD = re.compile(r"[\u3041-\u309f\u30a1-\u30ff\u3400-\u9fff々]+")
_KANJI = re.compile(r"[\u3400-\u9fff]")
_INTERFACE = re.compile(r"発生\s*[!！]")


def is_game_interface(text: str) -> bool:
    return bool(_INTERFACE.search(text) and ("友情" in text or "愛情" in text))


def is_store_download_card(text: str) -> bool:
    words = "".join(unicodedata.normalize("NFKC", text).casefold().split())
    return ("googleplay" in words and "appstore" in words and any(term in words for term in ("download", "下载", "下載", "ダウンロード"))
            and any(term in words for term in ("allrights", "publishedby", "copyright", "©")))


def normalize_ocr(text: str) -> str:
    result = unicodedata.normalize("NFKC", text)
    for before, after in (("フアイン", "ファイン"), ("トしーナー", "トレーナー"), ("メジ口", "メジロ"), ("揃つて", "揃って")):
        result = result.replace(before, after)
    return result


@lru_cache(maxsize=1)
def reading_version() -> str | None:
    try:
        return importlib.metadata.version("Janome")
    except importlib.metadata.PackageNotFoundError:
        return None


@lru_cache(maxsize=1)
def _tokenizer():
    from janome.tokenizer import Tokenizer

    return Tokenizer()


@lru_cache(maxsize=4096)
def _reading(text: str) -> str | None:
    if not reading_version():
        return None
    tokens = list(_tokenizer().tokenize(text))
    if not tokens or any(token.reading == "*" for token in tokens):
        return None
    return "".join(token.reading for token in tokens)


def correct_spelling(speech: str, visual: str) -> tuple[str, list[dict], list[dict]]:
    visual = normalize_ocr(visual)
    if not speech.strip() or not visual.strip() or is_game_interface(visual):
        return speech, [], []

    result, changes = speech, []
    unspaced = "".join(visual.split())
    for before, after in AUDITED_VARIANTS:
        count = min(result.count(before), unspaced.count(after))
        if count:
            result = result.replace(before, after, count)
            changes.append({"before": before, "after": after, "rule": "verified_spelling", "occurrences": count})

    # A shared reading alone does not establish meaning. Keep other homophones as
    # suggestions, especially kana-to-kanji changes such as センス → 扇子.
    matcher = SequenceMatcher(None, result, visual, autojunk=False)
    suggestions = []
    for op, left, right, first, last in matcher.get_opcodes():
        before, after = result[left:right], visual[first:last]
        if op != "replace" or not _WORD.fullmatch(before) or not _WORD.fullmatch(after) or not _KANJI.search(after):
            continue
        if not _KANJI.search(before) and not re.fullmatch(r"[\u30a1-\u30ff]+", before):
            continue  # ordinary kana/kanji orthography rarely needs review
        reading = _reading(before)
        if reading and reading == _reading(after):
            suggestions.append({"before": before, "after": after, "reading": reading})
    return result, changes, suggestions
