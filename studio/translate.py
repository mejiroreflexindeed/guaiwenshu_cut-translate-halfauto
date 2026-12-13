"""Translation and AI review of cues.

Work is done in small batches of neighbouring lines with the lines before them as context, so a single sentence
can be redone as cheaply as a whole film. A result is written only if the sentence it was made for is still the
same, which lets the user keep editing while a long translation runs.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
from typing import Awaitable, Callable

from . import glossary, llm, settings as settings_module
from .media import Cancelled
from .store import Project, text_hash

LOCAL_BATCH_LINES, LOCAL_BATCH_CHARS, LOCAL_CONTEXT = 8, 360, 4
API_BATCH_LINES, API_BATCH_CHARS, API_CONTEXT = 24, 1400, 6
REVIEW_BATCH = 30
Report = Callable[[float, str], Awaitable[None] | None]


def _one_line(text: str) -> str:
    return re.sub(r"\s*\n\s*", "　", text.strip())


def _batches(items: list[dict], max_lines: int, max_chars: int) -> list[list[dict]]:
    """Neighbouring cues together; a gap in the selection starts a new batch (so context stays local)."""
    batches, current, size = [], [], 0
    for item in items:
        apart = current and item["position"] != current[-1]["position"] + 1
        if current and (apart or len(current) >= max_lines or size + len(item["source"]) > max_chars):
            batches.append(current)
            current, size = [], 0
        current.append(item)
        size += len(item["source"])
    if current:
        batches.append(current)
    return batches


def _degenerate(source: str, target: str) -> bool:
    if not target.strip():
        return True
    if len(target) > len(source) * 3 + 24:
        return True
    return bool(re.search(r"(.{2,12}?)\1{4,}", target))


def missing_terms(source: str, target: str, terms: list[dict]) -> list[dict]:
    """Glossary terms that occur in the source but whose rendering (any of its alternatives) is not in the translation."""
    missing = []
    for term in glossary.terms_in(source, terms):
        options = [option.strip() for option in re.split(r"[/／|｜]", term["target"]) if option.strip()]
        if options and not any(option in target for option in options):
            missing.append(term)
    return missing


async def interruptible(work: Awaitable, cancel: threading.Event):
    """Await `work`, but give up the moment the job is cancelled (a model call can take minutes)."""
    task = asyncio.ensure_future(work)
    while not task.done():
        if cancel.is_set():
            task.cancel()
            raise Cancelled()
        await asyncio.wait([task], timeout=0.2)
    return task.result()


class Engine:
    """What a translation backend has to do: translate lines in order, given context lines and the glossary.
    `previous` holds the renderings the user asked to have redone, so the engine does not hand the same ones back."""

    name = ""
    can_review = False

    async def translate(self, lines: list[str], context: list[tuple[str, str]], terms: list[dict], notes: str, previous: list[str] | None = None) -> list[str]:
        raise NotImplementedError

    async def close(self) -> None:
        pass


class SakuraEngine(Engine):
    """A Sakura model behind llama-server. It answers line for line; if the line count comes back different the
    batch is halved until it matches, down to single lines."""

    name = "本机 Sakura"

    def __init__(self, base_url: str, model_name: str) -> None:
        self.url, self.version = base_url, llm.sakura_version(model_name)
        self.client = llm.http_client()
        self._renderings: dict[str, list[str]] = {}

    async def close(self) -> None:
        await self.client.aclose()

    def _prepare(self, text: str, terms: list[dict]) -> tuple[str, list[tuple[str, str, str]]]:
        used = glossary.terms_in(text, terms)
        if self.version == "0.9":                      # this model has no glossary input: put the fixed renderings into the text
            for term in used:
                text = glossary.put_in(text, term["source"], re.split(r"[/／|｜]", term["target"])[0].strip())
            return text, []
        return text, [(term["source"], term["target"], term["note"]) for term in used]

    async def _ask(self, lines: list[str], terms: list[dict], context: list[tuple[str, str]], penalty: float = 0.0, temperature: float = 0.1) -> list[str]:
        text, pairs = self._prepare("\n".join(lines), terms)
        known = [(source, target) for source, target in context[-LOCAL_CONTEXT:] if target.strip()]
        history = (self._prepare("\n".join(source for source, _ in known), terms)[0], "\n".join(target for _, target in known)) if known else None
        prompt = llm.sakura_prompt(text, pairs, self.version, history)
        answer = await llm.sakura_complete(self.client, self.url, prompt, source_chars=len(text), frequency_penalty=penalty, temperature=temperature)
        return [line.strip() for line in answer.split("\n") if line.strip()]

    async def _lines(self, lines: list[str], context: list[tuple[str, str]], terms: list[dict]) -> list[str]:
        answer = await self._ask(lines, terms, context)
        if len(answer) == len(lines) and not any(_degenerate(source, target) for source, target in zip(lines, answer)):
            return answer
        if len(lines) > 1:
            half = len(lines) // 2
            first = await self._lines(lines[:half], context, terms)
            return first + await self._lines(lines[half:], context + list(zip(lines[:half], first)), terms)
        joined = " ".join(answer)
        for penalty in (0.15, 0.3):                     # one line that came back empty or looping: push against repetition
            if not _degenerate(lines[0], joined):
                break
            joined = " ".join(await self._ask(lines, terms, context, penalty))
        return [joined]

    async def _own_renderings(self, term: dict) -> list[str]:
        """How the model itself words this term (asked once per term). A model without a glossary input tends to
        rephrase even a rendering that was put into the text; where its own wording shows up, the glossary's is put in."""
        if term["source"] not in self._renderings:
            wanted = re.split(r"[/／|｜]", term["target"])[0].strip()
            found = []
            for probe in (term["source"], wanted):
                answer = " ".join(await self._ask([probe], [], [])).strip(" 。．.！!？?，,、")
                if answer and answer != wanted and len(answer) >= 2 and answer not in found:
                    found.append(answer)
            self._renderings[term["source"]] = sorted(found, key=len, reverse=True)
        return self._renderings[term["source"]]

    async def _apply_glossary(self, line: str, text: str, terms: list[dict]) -> str:
        for term in missing_terms(line, text, terms):
            wanted = re.split(r"[/／|｜]", term["target"])[0].strip()
            for own in await self._own_renderings(term):
                if own in text:
                    text = text.replace(own, wanted)
                    break
        return text

    async def translate(self, lines: list[str], context: list[tuple[str, str]], terms: list[dict], notes: str, previous: list[str] | None = None) -> list[str]:
        result = await self._lines(lines, context, terms)
        for index, line in enumerate(lines):
            if missing_terms(line, result[index], terms):
                result[index] = await self._apply_glossary(line, result[index], terms)
            # A line is tried again, a little less cautiously each time, when it ignored the glossary or — on an explicit
            # "translate again" — came back exactly as the rendering the user was not happy with.
            def acceptable(text: str) -> bool:
                return bool(text) and not _degenerate(line, text) and not missing_terms(line, text, terms) and not (previous and text == previous[index])
            if acceptable(result[index]):
                continue
            for temperature in (0.4, 0.7, 0.9):
                retry = " ".join(await self._ask([line], terms, context + list(zip(lines[:index], result[:index])), temperature=temperature))
                if missing_terms(line, retry, terms):
                    retry = await self._apply_glossary(line, retry, terms)
                if acceptable(retry):
                    result[index] = retry
                    break
        return result


class ChatEngine(Engine):
    """Any OpenAI-compatible chat model (DeepSeek, OpenAI, a local server…). Lines go in numbered, come back as JSON."""

    name = "在线接口"
    can_review = True

    def __init__(self, api: dict, key: str, target: str, requirements: str, proxy: str = "") -> None:
        self.api, self.key, self.target, self.requirements = api, key, target, requirements
        self.client = llm.http_client(proxy)

    async def close(self) -> None:
        await self.client.aclose()

    def _system(self, terms: list[dict], notes: str) -> str:
        parts = [f"你是专业的日语视频字幕译者，把每一行日文翻译成{self.target}。", "翻译要求：\n" + self.requirements.strip()]
        if terms:
            parts.append("术语表（必须照此翻译）：\n" + "\n".join(f"{t['source']} → {t['target']}" + (f"（{t['note']}）" if t["note"] else "") for t in terms))
        if notes.strip():
            parts.append("这个视频的背景说明：\n" + notes.strip())
        parts.append("输出一个 JSON 对象：键是行号，值是该行的译文。逐行对应，不合并、不拆分、不遗漏，不要输出别的内容。")
        return "\n\n".join(parts)

    @staticmethod
    def _parse(content: str) -> dict:
        content = content.strip()
        found = re.search(r"\{.*\}", content, re.S)
        try:
            data = json.loads(found.group(0) if found else content)
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    async def translate(self, lines: list[str], context: list[tuple[str, str]], terms: list[dict], notes: str, previous: list[str] | None = None) -> list[str]:
        used = glossary.terms_in("\n".join(lines + [source for source, _ in context[-API_CONTEXT:]]), terms)
        body = ""
        if context:
            body += "前文（只用来理解上下文，不要翻译）：\n" + "\n".join(f"{source} ⇒ {target}" for source, target in context[-API_CONTEXT:] if target) + "\n\n"
        body += "待翻译：\n" + "\n".join(f"{number}: {line}" for number, line in enumerate(lines, start=1))
        if previous and any(previous):
            body += ("\n\n这些行之前的译法不合适（可能有错译、漏译或没按术语表），请重新对照原文给出更准确的译法，不要照抄：\n"
                     + "\n".join(f"{number}: {text}" for number, text in enumerate(previous, start=1) if text))
        content = await llm.chat(self.client, self.api, self.key, [{"role": "system", "content": self._system(used, notes)}, {"role": "user", "content": body}], json_mode=True)
        data = self._parse(content)
        result = [str(data.get(str(number), "")).strip() for number in range(1, len(lines) + 1)]
        missing = [index for index, value in enumerate(result) if not value]
        if missing and len(lines) > 1:                  # ask again for just the lines that did not come back
            again = await self.translate([lines[index] for index in missing], context, terms, notes)
            for index, value in zip(missing, again):
                result[index] = value
        return result

    async def review(self, pairs: list[tuple[str, str]], terms: list[dict], notes: str) -> list[dict]:
        used = glossary.terms_in("\n".join(source for source, _ in pairs), terms)
        system = ("你是日语字幕翻译的审校。逐行对照日文原文检查中文译文，只指出确实有问题的行：错译、漏译、多译（原文没有的内容）、"
                  "人名或术语与术语表不一致、主语或语气弄反。译文只是风格不同或有更好的说法时不要报告。\n")
        if used:
            system += "术语表：\n" + "\n".join(f"{t['source']} → {t['target']}" for t in used) + "\n"
        if notes.strip():
            system += "背景说明：\n" + notes.strip() + "\n"
        system += ('输出 JSON：{"issues": [{"line": 行号, "problem": "一句话说明问题", "suggestion": "改正后的完整译文"}]}。没有问题时输出 {"issues": []}。')
        body = "\n".join(f"{number}: {source}\n   译文：{target}" for number, (source, target) in enumerate(pairs, start=1))
        data = self._parse(await llm.chat(self.client, self.api, self.key, [{"role": "system", "content": system}, {"role": "user", "content": body}], json_mode=True))
        issues = []
        for item in data.get("issues") or []:
            try:
                line = int(item["line"])
            except (KeyError, TypeError, ValueError):
                continue
            if 1 <= line <= len(pairs) and str(item.get("problem") or "").strip():
                issues.append({"index": line - 1, "message": str(item["problem"]).strip(), "suggestion": str(item.get("suggestion") or "").strip()})
        return issues


async def make_engine(settings: dict, cancel: threading.Event | None, on_status: Callable[[str], None] | None = None) -> Engine:
    """The engine the settings ask for, started if it is the local one."""
    import asyncio
    config = settings["translate"]
    if config["engine"] == "api":
        return ChatEngine(config["api"], settings_module.api_key(), config["target"], config["requirements"], settings["network"].get("proxy", ""))
    local = config["local"]
    if local.get("endpoint"):
        return SakuraEngine(local["endpoint"], local.get("model") or "sakura")
    if on_status:
        on_status("正在加载翻译模型…")
    url = await asyncio.to_thread(llm.local_server.ensure, settings_module.tool(settings, "llama_server"), local["model"], int(local.get("gpu_layers", 999)), cancel)
    return SakuraEngine(url, local["model"])


async def translate_cues(project: Project, engine: Engine, cue_ids: list[str] | None, *, cancel: threading.Event, report: Report,
                         on_change: Callable[[dict], None], label: str, undoable: bool) -> dict:
    """Translate the given cues (or every cue still without a translation). Returns counts."""
    cues = project.cues()
    wanted = set(cue_ids) if cue_ids is not None else None
    items = [{"position": position, "id": cue["id"], "source": _one_line(cue["source"]), "raw": cue["source"], "target": cue["target"]}
             for position, cue in enumerate(cues)
             if cue["source"].strip() and ((cue["id"] in wanted) if wanted is not None else not cue["target"].strip())]
    if not items:
        return {"translated": 0, "skipped": 0}
    terms, notes = glossary.effective(project), project.meta("notes", "")
    local = isinstance(engine, SakuraEngine)
    batches = _batches(items, LOCAL_BATCH_LINES if local else API_BATCH_LINES, LOCAL_BATCH_CHARS if local else API_BATCH_CHARS)
    translated: dict[str, str] = {}
    done = skipped = 0
    for batch in batches:
        if cancel.is_set():
            raise Cancelled()
        first = batch[0]["position"]
        context = [(_one_line(cue["source"]), translated.get(cue["id"], cue["target"])) for cue in cues[max(0, first - API_CONTEXT):first] if cue["source"].strip()]
        redo = [item["target"].strip() for item in batch] if wanted is not None else None      # an explicit "again": not the same answer
        results = await interruptible(engine.translate([item["source"] for item in batch], context, terms, notes, redo), cancel)
        if cancel.is_set():
            raise Cancelled()
        current = project.get([item["id"] for item in batch])
        ops = []
        for item, target in zip(batch, results):
            now = current.get(item["id"])
            if now is None or now["source"] != item["raw"] or now["target"] != item["target"] or not target:
                skipped += 1                              # deleted, or edited by the user while this batch was away
                continue
            translated[item["id"]] = target
            ops.append({"op": "set", "id": item["id"], "fields": {"target": target, "target_by": "mt", "target_of": text_hash(item["raw"])}})
        if ops:
            on_change(project.apply(label, ops, undoable=undoable))
        done += len(ops)
        outcome = report((done + skipped) / len(items), f"已翻译 {done}/{len(items)} 句")
        if outcome is not None:
            await outcome
    return {"translated": done, "skipped": skipped}


async def review_cues(project: Project, engine: Engine, cue_ids: list[str] | None, *, cancel: threading.Event, report: Report) -> dict:
    """Ask a chat model to proof the translation. Findings land in the checks list with a suggested replacement."""
    if not isinstance(engine, ChatEngine):
        return {"reviewed": 0, "found": 0, "skipped": "AI 复查需要在线的通用大模型；本机 Sakura 只会翻译，不会审校。"}
    wanted = set(cue_ids) if cue_ids is not None else None
    cues = [cue for cue in project.cues() if cue["source"].strip() and cue["target"].strip() and (wanted is None or cue["id"] in wanted)]
    terms, notes, found = glossary.effective(project), project.meta("notes", ""), 0
    for start in range(0, len(cues), REVIEW_BATCH):
        if cancel.is_set():
            raise Cancelled()
        batch = cues[start:start + REVIEW_BATCH]
        issues = await interruptible(engine.review([(_one_line(cue["source"]), _one_line(cue["target"])) for cue in batch], terms, notes), cancel)
        rows = [{"cue_id": batch[issue["index"]]["id"], "rule": "ai", "message": issue["message"], "suggestion": issue["suggestion"],
                 "of": text_hash(batch[issue["index"]]["source"].strip() + "\n" + batch[issue["index"]]["target"].strip())} for issue in issues]
        project.set_ai_issues([cue["id"] for cue in batch], rows)
        found += len(rows)
        outcome = report(min(1.0, (start + len(batch)) / len(cues)), f"已复查 {start + len(batch)}/{len(cues)} 句，发现 {found} 处")
        if outcome is not None:
            await outcome
    return {"reviewed": len(cues), "found": found}
