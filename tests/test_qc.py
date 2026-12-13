"""The "需要看看" list: what gets flagged, what does not, and what the one-click fixes change."""

from studio import qc
from studio.store import text_hash

TERMS = [{"id": "t1", "source": "カツ丼", "target": "猪排盖饭", "note": "", "kind": "term"},
         {"id": "t2", "source": "トレーナー", "target": "训练员/教练", "note": "", "kind": "term"}]


def make(number, start, end, source="", target="", **more):
    return {"id": f"c{number}", "start": start, "end": end, "source": source, "target": target, "source_by": "manual", "target_of": "", "asr": None, **more}


def rules(findings, number):
    return [item["rule"] for item in findings.get(f"c{number}", [])]


def check(cues, **more):
    return qc.check(cues, terms=more.pop("terms", TERMS), **more)


def test_a_clean_pair_is_not_flagged():
    cues = [make(1, 0, 2000, "おはようございます。", "早安。"), make(2, 2500, 5000, "今日もいい天気ですね。", "今天也是个好天气呢。")]
    assert check(cues) == {}


def test_missing_translation_is_only_reported_once_translation_has_run():
    cues = [make(1, 0, 2000, "おはよう。", "")]
    assert rules(check(cues), 1) == ["untranslated"]
    assert check(cues, translating_done=False) == {}


def test_translation_made_for_an_older_source_is_stale():
    cues = [make(1, 0, 2000, "改过的原文。", "旧译文。", target_of=text_hash("原来的原文。"))]
    assert "stale" in rules(check(cues), 1)
    cues[0]["target_of"] = text_hash("改过的原文。")
    assert "stale" not in rules(check(cues), 1)


def test_glossary_term_missing_from_the_translation():
    cues = [make(1, 0, 2000, "カツ丼でいいですか。", "猪排盖浇饭可以吗？"), make(2, 3000, 5000, "カツ丼でいいですか。", "猪排盖饭可以吗？"),
            make(3, 6000, 8000, "トレーナーさん。", "教练。")]
    findings = check(cues)
    assert rules(findings, 1) == ["term"] and "猪排盖饭" in findings["c1"][0]["message"]
    assert rules(findings, 2) == [] and rules(findings, 3) == []          # either of the listed renderings counts


def test_kana_left_in_the_translation_unless_the_glossary_wants_it():
    cues = [make(1, 0, 2000, "すごいですね。", "真すごい呢。")]
    assert "kana_left" in rules(check(cues), 1)
    keep = [{"id": "k", "source": "すごい", "target": "すごい", "note": "", "kind": "term"}]
    assert "kana_left" not in rules(check(cues, terms=keep), 1)


def test_model_chatter_and_copied_source_are_flagged():
    cues = [make(1, 0, 2000, "こんにちは。", "以下是翻译：你好。"), make(2, 3000, 5000, "こんにちは。", "こんにちは。")]
    findings = check(cues)
    assert "leak" in rules(findings, 1) and "same_as_source" in rules(findings, 2)


def test_length_rule_ignores_short_greetings_but_catches_a_dropped_sentence():
    short = [make(1, 0, 2000, "おはようございます", "早安")]
    dropped = [make(1, 0, 6000, "今日の午後三時から体育館で全校集会を行いますので必ず参加してください", "好")]
    assert "length" not in rules(check(short), 1)
    assert "length" in rules(check(dropped), 1)


def test_numbers_must_match_unless_written_as_words():
    cues = [make(1, 0, 3000, "午後3時に集合です。", "下午集合。"), make(2, 4000, 7000, "午後3時に集合です。", "下午三点集合。")]
    findings = check(cues)
    assert "number" in rules(findings, 1) and "number" not in rules(findings, 2)


def test_overlap_and_its_fix():
    cues = [make(1, 0, 2600, "一。", "一。"), make(2, 2000, 4000, "二。", "二。")]
    assert rules(check(cues), 1) == ["overlap"]
    ops = qc.fix_ops(cues[0], cues[1], "trim")
    assert ops == [{"op": "set", "id": "c1", "fields": {"end": 1960}}]


def test_too_fast_offers_more_time_only_when_there_is_room():
    text = "这一句有很多很多很多字需要时间看完"
    roomy = [make(1, 0, 800, "長い文。", text), make(2, 6000, 8000, "次。", "下一句。")]
    cramped = [make(1, 0, 800, "長い文。", text), make(2, 850, 3000, "次。", "下一句。")]
    assert [item["fix"] for item in check(roomy)["c1"] if item["rule"] == "too_fast"] == ["extend"]
    assert [item["fix"] for item in check(cramped)["c1"] if item["rule"] == "too_fast"] == [None]
    end = qc.fix_ops(roomy[0], roomy[1], "extend")[0]["fields"]["end"]
    assert 800 < end <= roomy[1]["start"] - 40


def test_recognition_doubts():
    cues = [make(1, 0, 2000, "ご視聴ありがとうございました。", "感谢收看。", source_by="asr", asr={"prob": 0.9, "logprob": -0.2}),
            make(2, 3000, 5000, "えっと。", "那个。", source_by="asr", asr={"prob": 0.41, "logprob": -0.3}),
            make(3, 6000, 8000, "はい。", "是。", source_by="asr", asr={"prob": 0.95, "logprob": -0.1}),
            make(4, 20000, 22000, "静かな所。", "安静的地方。", source_by="asr", asr={"prob": 0.95, "logprob": -0.1})]
    findings = check(cues, speech=[[0, 2100], [2900, 5100], [5900, 8100]])
    assert rules(findings, 1) == ["hallucination"] and rules(findings, 2) == ["low_confidence"]
    assert rules(findings, 3) == [] and rules(findings, 4) == ["no_speech"]


def test_typed_text_is_never_doubted_as_recognition():
    cues = [make(1, 20000, 22000, "手で書いた。", "手写的。", asr={"prob": 0.1})]
    assert check(cues, speech=[[0, 1000]]) == {}


def test_three_identical_lines_in_a_row():
    cues = [make(n, n * 2000, n * 2000 + 1500, "はい。", "是。") for n in range(1, 4)]
    assert rules(check(cues), 3) == ["repeat"] and rules(check(cues), 2) == []


def test_dismissed_findings_stay_away():
    cues = [make(1, 0, 2000, "カツ丼でいいですか。", "猪排盖浇饭可以吗？")]
    assert check(cues, dismissed={("c1", "term")}) == {}


def test_ai_findings_last_only_while_the_text_is_unchanged():
    cues = [make(1, 0, 2000, "行きます。", "我走了。")]
    stored = {"c1": [{"message": "语气不符", "suggestion": "我出发了。", "of": text_hash("行きます。\n我走了。")}]}
    found = check(cues, ai=stored)["c1"][0]
    assert (found["rule"], found["fix"], found["suggestion"]) == ("ai", "apply", "我出发了。")
    cues[0]["target"] = "我出发了。"
    assert check(cues, ai=stored) == {}


def test_summary_counts_by_severity():
    cues = [make(1, 0, 2600, "一。", ""), make(2, 2000, 4000, "カツ丼。", "盖浇饭。")]
    assert qc.summary(check(cues)) == {"error": 2, "warn": 1, "info": 0, "cues": 2}


def test_a_voice_without_a_subtitle_is_pointed_out():
    """A sentence the recogniser left out shows as voice that no cue covers."""
    cues = [make(1, 2000, 4000, "おはようございます。", "早安。", source_by="asr"), make(2, 9000, 11000, "はい。", "是的。", source_by="asr")]
    speech = [[300, 1600], [1900, 4100], [5200, 7400], [8900, 11100]]
    found = check(cues, speech=speech, duration_ms=12000)
    assert rules(found, 1) == ["unheard", "unheard"] and rules(found, 2) == []          # before the first cue, and between the two
    assert "之后" in found["c1"][0]["message"] and "2.2 秒" in found["c1"][0]["message"] and "之前" in found["c1"][1]["message"]
    assert check(cues, speech=[[1900, 4100], [4300, 5000], [8900, 11100]], duration_ms=12000) == {}       # under a second: a breath, a cough
