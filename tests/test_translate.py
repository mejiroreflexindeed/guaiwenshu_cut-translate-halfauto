"""Translation bookkeeping, with a stand-in engine: batching, context, protection of the user's edits, cancelling."""

import asyncio
import threading
import time

import pytest

from studio import translate
from studio.media import Cancelled
from studio.store import text_hash

from conftest import cue


class Echo(translate.Engine):
    """Answers "译<line>" and remembers what it was asked."""

    def __init__(self, delay=0.0, during=None, prefix="译"):
        self.calls, self.delay, self.during, self.prefix = [], delay, during, prefix

    async def translate(self, lines, context, terms, notes, previous=None):
        self.calls.append({"lines": list(lines), "context": list(context), "previous": previous})
        if self.during:
            self.during()
        if self.delay:
            await asyncio.sleep(self.delay)
        return [self.prefix + line for line in lines]


def fill(project, count, gap=2000):
    change = project.apply("添加", [{"op": "add", "cue": cue(n * gap, n * gap + 1500, f"原文{n}")} for n in range(count)])
    return [item["id"] for item in sorted(change["upsert"], key=lambda item: item["start"])]


def run(project, engine, ids=None, cancel=None, undoable=False):
    changes = []
    result = asyncio.run(translate.translate_cues(project, engine, ids, cancel=cancel or threading.Event(), report=lambda value, text: None,
                                                  on_change=changes.append, label="翻译", undoable=undoable))
    return result, changes


def test_every_untranslated_cue_gets_a_translation_marked_with_its_source(project):
    fill(project, 60)
    engine = Echo()
    result, changes = run(project, engine)
    cues = project.cues()
    assert result == {"translated": 60, "skipped": 0}
    assert all(item["target"] == "译" + item["source"] and item["target_by"] == "mt" and item["target_of"] == text_hash(item["source"]) for item in cues)
    assert len(changes) == len(engine.calls) >= 1
    assert project.history_state()["undo"] == "添加"          # the automatic run does not fill the undo list


def test_later_batches_see_earlier_results_as_context(project):
    fill(project, 60)
    engine = Echo()
    run(project, engine)
    assert len(engine.calls) > 1
    assert engine.calls[0]["context"] == []
    assert engine.calls[1]["context"][-1] == (engine.calls[0]["lines"][-1], "译" + engine.calls[0]["lines"][-1])


def test_only_the_selected_cues_are_redone_and_the_old_wording_is_passed_on(project):
    ids = fill(project, 6)
    run(project, Echo())
    engine = Echo(prefix="新译")
    result, _ = run(project, engine, ids=[ids[2]], undoable=True)
    assert result["translated"] == 1 and [call["lines"] for call in engine.calls] == [["原文2"]]
    assert [item["target"] for item in project.cues()][1:4] == ["译原文1", "新译原文2", "译原文3"]
    assert engine.calls[0]["previous"] == ["译原文2"]
    assert [pair[0] for pair in engine.calls[0]["context"]] == ["原文0", "原文1"]
    assert project.history_state()["undo"] == "翻译"


def test_selected_cues_that_are_apart_go_in_separate_batches():
    items = [{"position": position, "id": str(position), "source": "あ" * 10} for position in (0, 1, 2, 7, 8)]
    assert [[item["position"] for item in batch] for batch in translate._batches(items, 8, 360)] == [[0, 1, 2], [7, 8]]
    assert [len(batch) for batch in translate._batches(items[:3], 2, 360)] == [2, 1]
    assert [len(batch) for batch in translate._batches(items[:3], 8, 15)] == [1, 1, 1]


def test_a_cue_the_user_edited_meanwhile_is_not_overwritten(project):
    ids = fill(project, 3)

    def user_types():
        project.apply("修改译文", [{"op": "set", "id": ids[1], "fields": {"target": "我自己写的"}}])
        project.apply("修改原文", [{"op": "set", "id": ids[2], "fields": {"source": "改过的原文"}}])
    result, _ = run(project, Echo(during=user_types))
    by_id = project.get(ids)
    assert result == {"translated": 1, "skipped": 2}
    assert by_id[ids[0]]["target"] == "译原文0" and by_id[ids[1]]["target"] == "我自己写的" and by_id[ids[2]]["target"] == ""


def test_stopping_does_not_wait_for_a_slow_answer_and_keeps_what_was_done(project):
    fill(project, 60)
    cancel, engine = threading.Event(), Echo(delay=0.0)
    slow = Echo(delay=30)

    async def scenario():
        first = asyncio.ensure_future(translate.translate_cues(project, slow, None, cancel=cancel, report=lambda v, t: None, on_change=lambda c: None,
                                                               label="翻译", undoable=False))
        await asyncio.sleep(0.3)
        started = time.monotonic()
        cancel.set()
        with pytest.raises(Cancelled):
            await first
        return time.monotonic() - started
    assert asyncio.run(scenario()) < 1.0
    assert all(not item["target"] for item in project.cues())
    result, _ = run(project, engine)                          # the same project carries on afterwards
    assert result["translated"] == 60


def test_cancel_between_batches_keeps_finished_batches(project):
    fill(project, 60)
    cancel = threading.Event()
    engine = Echo(during=lambda: None)
    engine.during = lambda: cancel.set() if len(engine.calls) == 2 else None
    with pytest.raises(Cancelled):
        run(project, engine, cancel=cancel)
    done = [item for item in project.cues() if item["target"]]
    assert 0 < len(done) < 60 and len(done) == len(engine.calls[0]["lines"])


def test_missing_terms_accepts_any_listed_rendering():
    terms = [{"source": "トレーナー", "target": "训练员/教练", "note": "", "kind": "term", "id": "1"}]
    assert translate.missing_terms("トレーナーさん", "老师", terms) == terms
    assert translate.missing_terms("トレーナーさん", "教练", terms) == []
    assert translate.missing_terms("先生", "老师", terms) == []


def test_runaway_output_is_recognised():
    assert translate._degenerate("はい。", "")
    assert translate._degenerate("はい。", "是" * 80)
    assert translate._degenerate("そうですね、そうですね。", "是啊是啊是啊是啊是啊是啊是啊")
    assert not translate._degenerate("今日もいい天気ですね。", "今天也是个好天气呢。")


class Scripted(translate.SakuraEngine):
    """The real local engine's logic with canned model answers instead of a running model."""

    def __init__(self, answers):
        self.version, self._renderings, self.answers, self.asked = "0.9", {}, answers, []

    async def _ask(self, lines, terms, context, penalty=0.0, temperature=0.1):
        self.asked.append((tuple(lines), temperature))
        return [self.answers.get(line, "？") for line in lines]


def test_local_engine_puts_the_glossary_wording_in_when_the_model_rephrases_it():
    terms = [{"id": "1", "source": "カツ丼", "target": "猪排盖饭", "note": "", "kind": "term"}]
    engine = Scripted({"カツ丼でいいですか。": "猪排盖浇饭可以吗？", "カツ丼": "猪排盖浇饭", "猪排盖饭": "猪排盖浇饭"})
    assert asyncio.run(engine.translate(["カツ丼でいいですか。"], [], terms, "")) == ["猪排盖饭可以吗？"]
    assert ("カツ丼",) in [lines for lines, _ in engine.asked]
    before = len(engine.asked)
    asyncio.run(engine.translate(["カツ丼でいいですか。"], [], terms, ""))
    assert [lines for lines, _ in engine.asked[before:]].count(("カツ丼",)) == 0      # the model's own wording is asked for once
