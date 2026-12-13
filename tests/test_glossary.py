"""Names without a fixed translation are found in the recognised text, so the user can settle them once."""

from studio import glossary

from conftest import cue


def lines(*texts):
    return [{**cue(index * 1000, index * 1000 + 900, text), "id": f"c{index}"} for index, text in enumerate(texts)]


def test_unknown_katakana_words_are_suggested_and_everyday_ones_are_not():
    found = glossary.candidates(lines("トレーナーさんとフルールドシュマンちゃん", "フルールドシュマンは強い", "ランダムボイスのカメラ"), [])
    assert [(item["word"], item["count"], item["cues"]) for item in found] == [("フルールドシュマン", 2, ["c0", "c1"])]


def test_a_name_that_differs_by_a_sound_is_pointed_at_the_more_frequent_spelling():
    found = {item["word"]: item for item in glossary.candidates(lines("フルールドシュマンちゃん", "フルールドシュマンは強い", "ウールドシュマンちゃん"), [])}
    assert found["ウールドシュマン"]["like"] == "フルールドシュマン" and found["フルールドシュマン"]["like"] == ""


def test_a_word_with_a_fixed_translation_is_no_longer_suggested_but_its_mishearings_are():
    terms = [{"id": "1", "source": "フルールドシュマン", "target": "芙蕾尔德舍曼", "note": "", "kind": "term"}]
    found = glossary.candidates(lines("フルールドシュマンちゃん", "ウールドシュマンちゃん"), terms)
    assert [(item["word"], item["like"]) for item in found] == [("ウールドシュマン", "フルールドシュマン")]
    fixed = terms + [{"id": "2", "source": "ウールドシュマン", "target": "フルールドシュマン", "note": "", "kind": "asr_fix"}]
    assert glossary.candidates(lines("フルールドシュマンちゃん", "ウールドシュマンちゃん"), fixed) == []


def test_katakana_that_always_carries_the_same_kanji_is_one_word():
    found = glossary.candidates(lines("かわいいモブウマ娘", "モブウマ娘が走る"), [])
    assert [item["word"] for item in found] == ["モブウマ娘"]


def test_a_term_counts_only_where_it_stands_as_a_word():
    """作ったわけです has the letters of たわけ in it; that is no reason to translate "fool"."""
    terms = [{"id": "1", "source": "たわけ", "target": "蠢货", "note": "", "kind": "term"}]
    assert glossary.terms_in("総合委員会を作ったわけですけれども", terms) == []
    assert glossary.terms_in("作ったわけだ、このたわけが", terms) == terms
    assert glossary.put_in("作ったわけだ、このたわけが", "たわけ", "蠢货") == "作ったわけだ、この蠢货が"


def test_names_made_of_several_words_are_still_found():
    terms = [{"id": "1", "source": "メジロアルダン", "target": "目白阿尔丹", "note": "", "kind": "term"},
             {"id": "2", "source": "カツ丼", "target": "猪排盖饭", "note": "", "kind": "term"}]
    assert glossary.terms_in("メジロアルダンさんとカツ丼を食べた", terms) == terms
