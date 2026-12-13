"""A project: one folder with `project.db` (SQLite) next to its media and exports.

Every change is one transaction, so there is no "save" step and a crash loses nothing. User-visible edits are
recorded with before/after snapshots, which is what undo and redo replay — also after the program is restarted.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from . import paths

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cues (
    id TEXT PRIMARY KEY, start INTEGER NOT NULL, "end" INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT '', target TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
    source_by TEXT NOT NULL DEFAULT 'manual', target_by TEXT NOT NULL DEFAULT '', target_of TEXT NOT NULL DEFAULT '',
    asr TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS cues_start ON cues (start);
CREATE TABLE IF NOT EXISTS history (seq INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT NOT NULL, before TEXT NOT NULL, after TEXT NOT NULL,
    undone INTEGER NOT NULL DEFAULT 0, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS terms (id TEXT PRIMARY KEY, source TEXT NOT NULL, target TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'term');
CREATE TABLE IF NOT EXISTS ai_issues (cue_id TEXT NOT NULL, rule TEXT NOT NULL, message TEXT NOT NULL, suggestion TEXT NOT NULL DEFAULT '',
    of TEXT NOT NULL DEFAULT '', PRIMARY KEY (cue_id, rule));
CREATE TABLE IF NOT EXISTS dismissed (cue_id TEXT NOT NULL, rule TEXT NOT NULL, PRIMARY KEY (cue_id, rule));
CREATE TABLE IF NOT EXISTS asr_blocks (idx INTEGER PRIMARY KEY, start INTEGER NOT NULL, "end" INTEGER NOT NULL, done INTEGER NOT NULL DEFAULT 0);
"""
CUE_FIELDS = ("id", "start", "end", "source", "target", "note", "source_by", "target_by", "target_of", "asr")
EDITABLE = {"start", "end", "source", "target", "note", "source_by", "target_by", "target_of", "asr"}
HISTORY_LIMIT = 400
TIME_GRID = 10                            # ms; the precision of ASS, so the preview and the final render agree

DEFAULT_STYLE = {
    "font": "Microsoft YaHei", "size": 58, "bold": True, "color": "#FFFFFF", "outline_color": "#101010", "outline": 3.0, "shadow": 0.0,
    "margin_v": 48, "bilingual": "none",   # none | below (original under the translation) | above
    "source_scale": 0.62, "source_color": "#E8E8E8", "max_chars": 22,
    "cover": 0, "cover_color": "#101010",  # percent of the picture height covered at the bottom (subtitles already in the picture)
}


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def text_hash(text: str) -> str:
    return hashlib.sha1(" ".join(text.split()).encode("utf-8")).hexdigest()[:12]


def grid(value: float) -> int:
    return max(0, int(round(float(value) / TIME_GRID)) * TIME_GRID)


def _row_to_cue(row: sqlite3.Row) -> dict:
    cue = {key: row[key] for key in CUE_FIELDS}
    cue["asr"] = json.loads(cue["asr"]) if cue["asr"] else None
    return cue


class Project:
    def __init__(self, directory: Path | str):
        self.dir = Path(directory)
        if not (self.dir / "project.db").is_file():
            raise FileNotFoundError(f"这里没有项目：{self.dir}")
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.dir / "project.db"), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self.id = self.meta("id")

    # ---- creation
    @classmethod
    def create(cls, root: Path | str, name: str, *, source: dict, languages: dict | None = None) -> "Project":
        directory = paths.unique_path(Path(root) / paths.safe_name(name))
        for sub in ("media", "导出", "logs"):
            (directory / sub).mkdir(parents=True)
        db = sqlite3.connect(str(directory / "project.db"))
        db.executescript(SCHEMA)
        initial = {"id": uuid.uuid4().hex, "name": directory.name, "created": time.time(), "source": source, "rev": 0,
                   "languages": languages or {"source": "ja", "target": "简体中文"}, "style": DEFAULT_STYLE, "notes": ""}
        db.executemany("INSERT INTO meta (key, value) VALUES (?, ?)", [(key, json.dumps(value, ensure_ascii=False)) for key, value in initial.items()])
        db.commit()
        db.close()
        return cls(directory)

    def close(self) -> None:
        with self.lock:
            self.db.close()

    # ---- meta
    def meta(self, key: str, default=None):
        with self.lock:
            row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_meta(self, key: str, value) -> None:
        with self.lock:
            self.db.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                            (key, json.dumps(value, ensure_ascii=False)))

    def media_path(self, name: str) -> Path:
        return self.dir / "media" / name

    def style(self) -> dict:
        return {**DEFAULT_STYLE, **(self.meta("style") or {})}

    # ---- cues
    def cues(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute('SELECT * FROM cues ORDER BY start, "end", id').fetchall()
        return [_row_to_cue(row) for row in rows]

    def get(self, ids: list[str]) -> dict[str, dict]:
        if not ids:
            return {}
        with self.lock:
            rows = self.db.execute(f"SELECT * FROM cues WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
        return {row["id"]: _row_to_cue(row) for row in rows}

    def _write(self, cue: dict) -> None:
        values = [cue.get(key, "") for key in CUE_FIELDS]
        values[CUE_FIELDS.index("asr")] = json.dumps(cue["asr"], ensure_ascii=False) if cue.get("asr") else ""
        self.db.execute(f"INSERT OR REPLACE INTO cues ({','.join(chr(34) + key + chr(34) for key in CUE_FIELDS)}) VALUES ({','.join('?' * len(CUE_FIELDS))})", values)

    @staticmethod
    def _normalise(cue: dict) -> dict:
        cue["start"] = grid(cue.get("start", 0))
        cue["end"] = max(cue["start"] + TIME_GRID, grid(cue.get("end", cue["start"] + 1000)))
        for key in ("source", "target", "note"):
            cue[key] = str(cue.get(key) or "").replace("\r\n", "\n").strip("\n")
        cue.setdefault("source_by", "manual")
        cue.setdefault("target_by", "")
        cue.setdefault("target_of", "")
        cue.setdefault("asr", None)
        return cue

    def apply(self, label: str, ops: list[dict], *, undoable: bool = True) -> dict:
        """Apply cue operations atomically: {"op": "set", "id", "fields"} | {"op": "add", "cue"} | {"op": "del", "id"}."""
        with self.lock:
            ids = [op["id"] for op in ops if op["op"] in ("set", "del")]
            existing = self.get(ids)
            before: dict[str, dict | None] = {}
            after: dict[str, dict | None] = {}
            for op in ops:
                if op["op"] == "add":
                    cue = self._normalise({**op["cue"], "id": op["cue"].get("id") or new_id()})
                    before.setdefault(cue["id"], None)
                    after[cue["id"]] = cue
                elif op["id"] in existing or op["id"] in after:
                    current = after[op["id"]] if op["id"] in after else existing[op["id"]]
                    before.setdefault(op["id"], existing.get(op["id"]))
                    if op["op"] == "del":
                        after[op["id"]] = None
                    elif current is not None:
                        fields = {key: value for key, value in op["fields"].items() if key in EDITABLE}
                        after[op["id"]] = self._normalise({**current, **fields})
            changed = {cue_id: cue for cue_id, cue in after.items() if cue != before.get(cue_id)}
            if not changed:
                return {"rev": self.meta("rev", 0), "upsert": [], "remove": []}
            self.db.execute("BEGIN")
            try:
                self._store(changed)
                if undoable:
                    self.db.execute("DELETE FROM history WHERE undone = 1")
                    self.db.execute("INSERT INTO history (label, before, after, at) VALUES (?, ?, ?, ?)",
                                    (label, json.dumps({k: before.get(k) for k in changed}, ensure_ascii=False), json.dumps(changed, ensure_ascii=False), time.time()))
                    self.db.execute("DELETE FROM history WHERE seq <= (SELECT MAX(seq) FROM history) - ?", (HISTORY_LIMIT,))
                rev = self._bump()
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            return {"rev": rev, "upsert": [cue for cue in changed.values() if cue], "remove": [k for k, cue in changed.items() if cue is None]}

    def _store(self, snapshot: dict[str, dict | None]) -> None:
        for cue_id, cue in snapshot.items():
            if cue is None:
                self.db.execute("DELETE FROM cues WHERE id = ?", (cue_id,))
            else:
                self._write(cue)

    def _bump(self) -> int:
        rev = int(self.meta("rev", 0)) + 1
        self.db.execute("INSERT INTO meta (key, value) VALUES ('rev', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(rev),))
        self.db.execute("INSERT INTO meta (key, value) VALUES ('updated', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(time.time()),))
        return rev

    def _replay(self, *, undo: bool) -> dict | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM history WHERE undone = ? ORDER BY seq " + ("DESC" if undo else "ASC") + " LIMIT 1", (0 if undo else 1,)).fetchone()
            if row is None:
                return None
            snapshot = json.loads(row["before"] if undo else row["after"])
            self.db.execute("BEGIN")
            try:
                self._store(snapshot)
                self.db.execute("UPDATE history SET undone = ? WHERE seq = ?", (1 if undo else 0, row["seq"]))
                rev = self._bump()
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            return {"rev": rev, "label": row["label"], "upsert": [cue for cue in snapshot.values() if cue], "remove": [k for k, cue in snapshot.items() if cue is None]}

    def undo(self) -> dict | None:
        return self._replay(undo=True)

    def redo(self) -> dict | None:
        return self._replay(undo=False)

    def history_state(self) -> dict:
        with self.lock:
            undo = self.db.execute("SELECT label FROM history WHERE undone = 0 ORDER BY seq DESC LIMIT 1").fetchone()
            redo = self.db.execute("SELECT label FROM history WHERE undone = 1 ORDER BY seq ASC LIMIT 1").fetchone()
        return {"undo": undo["label"] if undo else None, "redo": redo["label"] if redo else None}

    # ---- project glossary (the shared one lives in the app data folder, see glossary.py)
    def terms(self) -> list[dict]:
        with self.lock:
            return [dict(row) for row in self.db.execute("SELECT * FROM terms ORDER BY kind, source")]

    def put_term(self, term: dict) -> dict:
        term = {"id": term.get("id") or new_id(), "source": term["source"].strip(), "target": term["target"].strip(),
                "note": (term.get("note") or "").strip(), "kind": term.get("kind") or "term"}
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO terms (id, source, target, note, kind) VALUES (:id, :source, :target, :note, :kind)", term)
        return term

    def delete_term(self, term_id: str) -> None:
        with self.lock:
            self.db.execute("DELETE FROM terms WHERE id = ?", (term_id,))

    # ---- AI findings and what the user waved through
    def ai_issues(self) -> dict[str, list[dict]]:
        result: dict[str, list[dict]] = {}
        with self.lock:
            for row in self.db.execute("SELECT * FROM ai_issues"):
                result.setdefault(row["cue_id"], []).append(dict(row))
        return result

    def set_ai_issues(self, cue_ids: list[str], issues: list[dict]) -> None:
        with self.lock:
            self.db.execute("BEGIN")
            self.db.executemany("DELETE FROM ai_issues WHERE cue_id = ?", [(cue_id,) for cue_id in cue_ids])
            self.db.executemany("INSERT OR REPLACE INTO ai_issues (cue_id, rule, message, suggestion, of) VALUES (:cue_id, :rule, :message, :suggestion, :of)", issues)
            self._bump()
            self.db.execute("COMMIT")

    def dismissed(self) -> set[tuple[str, str]]:
        with self.lock:
            return {(row["cue_id"], row["rule"]) for row in self.db.execute("SELECT * FROM dismissed")}

    def dismiss(self, cue_id: str, rule: str, *, restore: bool = False) -> None:
        with self.lock:
            if restore:
                self.db.execute("DELETE FROM dismissed WHERE cue_id = ? AND rule = ?", (cue_id, rule))
            else:
                self.db.execute("INSERT OR IGNORE INTO dismissed (cue_id, rule) VALUES (?, ?)", (cue_id, rule))

    # ---- recognition checkpoints
    def asr_blocks(self) -> list[dict]:
        with self.lock:
            return [dict(row) for row in self.db.execute("SELECT * FROM asr_blocks ORDER BY idx")]

    def set_asr_blocks(self, blocks: list[tuple[int, int]]) -> None:
        with self.lock:
            self.db.execute("BEGIN")
            self.db.execute("DELETE FROM asr_blocks")
            self.db.executemany('INSERT INTO asr_blocks (idx, start, "end") VALUES (?, ?, ?)', [(i, s, e) for i, (s, e) in enumerate(blocks)])
            self.db.execute("COMMIT")

    def finish_asr_block(self, index: int) -> None:
        with self.lock:
            self.db.execute("UPDATE asr_blocks SET done = 1 WHERE idx = ?", (index,))

    def summary(self) -> dict:
        with self.lock:
            counts = self.db.execute("SELECT COUNT(*) AS total, SUM(target != '') AS translated FROM cues").fetchone()
        return {"id": self.id, "name": self.meta("name"), "dir": str(self.dir), "source": self.meta("source"), "media": self.meta("media"),
                "audio_index": self.meta("audio_index"), "preview": self.meta("preview") or {"state": "none"}, "style": self.style(),
                "languages": self.meta("languages"), "notes": self.meta("notes", ""), "rev": self.meta("rev", 0), "updated": self.meta("updated"),
                "stages": self.meta("stages") or {}, "cue_count": counts["total"] or 0, "translated_count": counts["translated"] or 0,
                "history": self.history_state(), "speech": self.meta("speech") or []}


# --------------------------------------------------------------------------- the list of known projects

def _registry_path() -> Path:
    return paths.app_data() / "projects.json"


def registry() -> list[dict]:
    try:
        entries = json.loads(_registry_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [entry for entry in entries if (Path(entry["dir"]) / "project.db").is_file()]


def remember(project: Project) -> None:
    entries = [entry for entry in registry() if entry["id"] != project.id and entry["dir"] != str(project.dir)]
    media = project.meta("media") or {}
    entries.insert(0, {"id": project.id, "dir": str(project.dir), "name": project.meta("name"), "opened": time.time(),
                       "duration_ms": media.get("duration_ms", 0), "source": (project.meta("source") or {}).get("path", "")})
    _registry_path().write_text(json.dumps(entries[:60], ensure_ascii=False, indent=1), encoding="utf-8")


def forget(project_id: str) -> None:
    _registry_path().write_text(json.dumps([entry for entry in registry() if entry["id"] != project_id], ensure_ascii=False, indent=1), encoding="utf-8")
