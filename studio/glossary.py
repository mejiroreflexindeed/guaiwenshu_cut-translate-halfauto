"""Names, terms and recognition fixes.

Two kinds of entry, both "source → target":
- `term`: how a Japanese name or term is written in the translation (used by the translator and by the checks);
- `asr_fix`: what the recogniser tends to mishear → the correct Japanese (applied to recognised text).

Entries are shared by all projects (kept in the app data folder) or belong to one project; a project entry wins.
The dictionaries of the previous program are imported once so nothing the user built up is lost.
"""

from __future__ import annotations

import difflib
import functools
import json
import re
import threading
from collections import Counter
from pathlib import Path

from . import paths
from .store import Project, new_id

_lock = threading.RLock()


def _path() -> Path:
    return paths.app_data() / "glossary.json"


def shared() -> list[dict]:
    with _lock:
        if not _path().is_file():
            seeded = import_legacy(paths.REPO_DIR / "legacy" / "app" / "config")
            _save(seeded)
            return seeded
        try:
            return json.loads(_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []


def _save(terms: list[dict]) -> None:
    temporary = _path().with_suffix(".tmp")
    temporary.write_text(json.dumps(terms, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(_path())


def put_shared(term: dict) -> dict:
    term = {"id": term.get("id") or new_id(), "source": term["source"].strip(), "target": term["target"].strip(),
            "note": (term.get("note") or "").strip(), "kind": term.get("kind") or "term"}
    with _lock:
        terms = [item for item in shared() if item["id"] != term["id"] and not (item["source"] == term["source"] and item["kind"] == term["kind"])]
        terms.append(term)
        _save(sorted(terms, key=lambda item: (item["kind"], item["source"])))
    return term


def delete_shared(term_id: str) -> None:
    with _lock:
        _save([item for item in shared() if item["id"] != term_id])


def parse_file(path: Path) -> list[dict]:
    """Read a dictionary file: the old glossary JSON, or text with `source<TAB>target[<TAB>note]` per line (// comments)."""
    name, terms = path.name.lower(), []
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix.lower() == ".json":
        for source, value in json.loads(text).items():
            if isinstance(value, dict):
                note = "；".join(f"{key}: {item}" for key, item in value.items() if key not in ("default", "possessive") and isinstance(item, str))
                target = str(value.get("default") or "")
            else:
                target, note = str(value), ""
            if source.strip() and target.strip():
                terms.append({"id": new_id(), "source": source.strip(), "target": target.strip(), "note": note, "kind": "term"})
        return terms
    kind = "asr_fix" if "pre" in name else "term"
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("//"):
            continue
        parts = [part.strip() for part in line.split("\t")]
        if len(parts) >= 2 and parts[0] and parts[1]:
            terms.append({"id": new_id(), "source": parts[0], "target": parts[1], "note": parts[2] if len(parts) > 2 else "", "kind": kind})
    return terms


def import_legacy(config_dir: Path) -> list[dict]:
    """The previous program's seeds: translation_glossary.json and dict_gpt.txt are terms, dict_pre.txt fixes recognition."""
    terms: dict[tuple[str, str], dict] = {}
    for name in ("translation_glossary.json", "dict_gpt.txt", "dict_pre.txt"):
        path = config_dir / name
        if path.is_file():
            try:
                for term in parse_file(path):
                    terms.setdefault((term["kind"], term["source"]), term)
            except (OSError, ValueError):
                continue
    return sorted(terms.values(), key=lambda item: (item["kind"], item["source"]))


def effective(project: Project | None) -> list[dict]:
    """Shared entries overlaid with the project's own. Longest source first, so longer names match before their parts."""
    merged = {(term["kind"], term["source"]): {**term, "scope": "shared"} for term in shared()}
    if project is not None:
        for term in project.terms():
            merged[(term["kind"], term["source"])] = {**term, "scope": "project"}
    return sorted(merged.values(), key=lambda item: (-len(item["source"]), item["source"]))


def apply_asr_fixes(text: str, terms: list[dict]) -> str:
    for term in terms:
        if term["kind"] == "asr_fix" and term["source"] in text:
            text = text.replace(term["source"], term["target"])
    return text


_NAME = re.compile(r"[ァ-ヴー]{3,}")
_KANJI = re.compile(r"[一-龯々]")
_common: dict[str, bool] = {}


def _is_common(word: str) -> bool:
    """A katakana word every dictionary has (トレーナー, ランダムボイス) needs no fixed translation; a name does."""
    if word not in _common:
        try:
            from .segment import tokenizer
            _common[word] = all(token.node_type != "UNKNOWN" for token in tokenizer().tokenize(word))
        except Exception:  # noqa: BLE001 - without the tokenizer nothing can be told apart: suggest nothing
            _common[word] = True
    return _common[word]


def _alike(a: str, b: str) -> float:
    if min(len(a), len(b)) < 4 or abs(len(a) - len(b)) > 2:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def candidates(cues: list[dict], terms: list[dict], limit: int = 60) -> list[dict]:
    """Words in the original text that look like names or jargon and have no fixed translation yet.

    These are what a translation model writes differently from line to line. Each comes with how often it occurs,
    where, and `like`: a more frequent word or a glossary name it differs from by a sound or two (probably the
    same name misheard)."""
    seen: dict[str, list[tuple[str, str]]] = {}        # katakana run -> [(cue id, the character after it)]
    for cue in cues:
        text = cue["source"]
        for match in _NAME.finditer(text):
            seen.setdefault(match.group(), []).append((cue["id"], text[match.end():match.end() + 1]))
    counts: Counter[str] = Counter()
    where: dict[str, list[str]] = {}
    for run, places in seen.items():
        if _is_common(run):
            continue
        tails = {tail for _, tail in places}
        tail = next(iter(tails)) if len(places) >= 2 and len(tails) == 1 else ""
        word = run + tail if _KANJI.match(tail or " ") else run          # モブウマ + 娘, every time: that is the word
        counts[word], where[word] = len(places), [cue_id for cue_id, _ in places]
    fixed = [term["source"] for term in terms]
    names = [word for word in counts if not any(word in source for source in fixed)]
    known = [term["source"] for term in terms if term["kind"] == "term" and _NAME.fullmatch(term["source"])]
    result = []
    for word in names:
        rivals = [other for other in names if other != word and counts[other] >= counts[word]] + known
        best = max(rivals, key=lambda other: _alike(word, other), default="")
        result.append({"word": word, "count": counts[word], "cues": where[word][:50], "like": best if best and _alike(word, best) >= 0.75 else ""})
    return sorted(result, key=lambda item: -item["count"])[:limit]


@functools.lru_cache(maxsize=4096)
def _words(text: str) -> tuple[tuple[int, str, str], ...]:
    """(offset, word, kind) for every word of a text; empty when the word splitter is not there."""
    try:
        from .segment import tokenizer
        position, result = 0, []
        for token in tokenizer().tokenize(text):
            result.append((position, token.surface, token.part_of_speech.split(",")[0]))
            position += len(token.surface)
        return tuple(result)
    except Exception:  # noqa: BLE001
        return ()


def occurrences(text: str, source: str) -> list[int]:
    """Where `source` stands in `text` as the word it is - not where the same letters happen to meet.

    作ったわけです contains the letters of たわけ ("fool"), made of the end of one word and another word. A term counts
    only where the text is read there the way the term reads on its own."""
    found, start = [], text.find(source)
    alone = [(word, kind) for _, word, kind in _words(source)]
    while start != -1:
        inside = [(word, kind) for offset, word, kind in _words(text) if start <= offset and offset + len(word) <= start + len(source)]
        if not alone or not _words(text) or inside == alone:
            found.append(start)
        start = text.find(source, start + 1)
    return found


def put_in(text: str, source: str, replacement: str) -> str:
    """`text` with `replacement` wherever `source` stands as a word (see `occurrences`)."""
    for start in reversed(occurrences(text, source)):
        text = text[:start] + replacement + text[start + len(source):]
    return text


def terms_in(text: str, terms: list[dict]) -> list[dict]:
    """Glossary terms that occur in this text, without counting a short term inside a longer matched one."""
    found, covered = [], [False] * len(text)
    for term in terms:
        if term["kind"] != "term" or term["source"] not in text:
            continue
        for start in occurrences(text, term["source"]):
            span = range(start, start + len(term["source"]))
            if not any(covered[i] for i in span):
                for i in span:
                    covered[i] = True
                if term not in found:
                    found.append(term)
    return found
