"""Cue times come from the sound, not from the recogniser's loose word times.

The waveform here is synthetic (quiet background, loud where a voice "speaks"), so the true start and end of every
sentence are known exactly.
"""

import numpy as np

from studio import segment


def waveform(spans, total_ms=9000, seed=7):
    rng = np.random.default_rng(seed)
    peaks = rng.integers(0, 3, total_ms // 10).astype(np.uint8)
    for start, end in spans:
        peaks[start // 10:end // 10] = rng.integers(60, 120, (end - start) // 10)
    return peaks


def word(start, end, text, probability=0.9):
    return {"s": start, "e": end, "w": text, "p": probability}


SPOKEN = [(1000, 2500), (3200, 4600), (6000, 7000)]
# what a recogniser typically reports: starts early, ends early, silence counted into the next sentence
LOOSE = [{"start": 700, "end": 2300, "text": "おはようございます。", "words": []},
         {"start": 2400, "end": 4400, "text": "今日もいい天気ですね。", "words": []},
         {"start": 5800, "end": 6900, "text": "はい。", "words": []}]


def test_each_sentence_is_placed_on_its_voice():
    cues = segment.build_cues(LOOSE, peaks=waveform(SPOKEN))
    assert [(cue["start"], cue["end"]) for cue in cues] == SPOKEN
    assert [cue["source"] for cue in cues] == ["おはようございます。", "今日もいい天気ですね。", "はい。"]
    assert all(cue["source_by"] == "asr" for cue in cues)


def test_a_pause_inside_one_recognised_segment_cuts_it_at_the_sentence_boundary():
    words = [word(700, 1300, "おはよう"), word(1300, 2300, "ございます。"), word(2300, 3500, "今日も"), word(3500, 4000, "いい"), word(4000, 4400, "天気ですね。")]
    merged = [{"start": 700, "end": 4400, "text": "おはようございます。今日もいい天気ですね。", "words": words}]
    cues = segment.build_cues(merged, peaks=waveform(SPOKEN[:2]))
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(1000, 2500, "おはようございます。"), (3200, 4600, "今日もいい天気ですね。")]


def test_without_a_waveform_the_word_times_decide():
    words = [word(700, 1300, "おはよう"), word(1300, 2300, "ございます。"), word(2300, 3500, "今日も"), word(3500, 4400, "いい天気ですね。")]
    cues = segment.build_cues([{"start": 700, "end": 4400, "text": "", "words": words}])
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(700, 2300, "おはようございます。"), (2300, 4400, "今日もいい天気ですね。")]


def test_where_the_sound_cannot_tell_voice_from_background_the_recognised_times_are_kept():
    noise = np.random.default_rng(1).integers(40, 60, 900).astype(np.uint8)
    cues = segment.build_cues(LOOSE[:2], peaks=noise)
    assert [(cue["start"], cue["end"]) for cue in cues] == [(700, 2300), (2400, 4400)]


def test_recognition_quality_travels_with_the_cue():
    segments = [{"start": 900, "end": 2400, "text": "", "logprob": -0.31, "no_speech": 0.02, "ratio": 1.1,
                 "words": [word(900, 1500, "おはよう", 0.5), word(1500, 2400, "ございます。", 0.9)]}]
    cue = segment.build_cues(segments, peaks=waveform(SPOKEN))[0]
    assert cue["asr"] == {"logprob": -0.31, "no_speech": 0.02, "ratio": 1.1, "prob": 0.74}       # the mean over the characters of this cue


def test_recognition_fixes_from_the_glossary_are_applied():
    terms = [{"id": "1", "source": "アルダム", "target": "アルダン", "note": "", "kind": "asr_fix"}]
    cues = segment.build_cues([{"start": 900, "end": 2400, "text": "おはよう、アルダム。", "words": []}], peaks=waveform(SPOKEN), terms=terms)
    assert cues[0]["source"] == "おはよう、アルダン。"


def test_a_long_sentence_is_cut_at_a_comma_not_in_the_middle_of_a_word():
    text = "明日の午後は図書館で勉強してから、みんなで一緒に新しくできた駅前の店へ晩ご飯を食べに行こうと思っています。"
    cues = segment.build_cues([{"start": 1000, "end": 8000, "text": text, "words": []}], peaks=waveform([(1000, 8000)]))
    assert len(cues) >= 2 and "".join(cue["source"] for cue in cues) == text
    assert cues[0]["source"].endswith("、")
    assert all(left["end"] <= right["start"] for left, right in zip(cues, cues[1:]))


def test_settle_adds_reading_room_without_overlapping_neighbours():
    cues = segment.settle([{"start": 1000, "end": 2500}, {"start": 2560, "end": 2900}, {"start": 6000, "end": 6200}], ceiling=9000)
    assert cues[0]["start"] == 1000 - segment.LEAD_IN
    assert all(left["end"] + segment.MIN_GAP <= right["start"] for left, right in zip(cues, cues[1:]))
    assert cues[2]["end"] - cues[2]["start"] >= segment.MIN_SHOW            # a short "はい" stays up long enough to read
    assert cues[1]["end"] >= 2900                                           # never shorter than the speech itself


def test_settle_respects_the_cues_around_a_re_recognised_stretch():
    cues = segment.settle([{"start": 5000, "end": 5200}], floor=4990, ceiling=5600)
    assert cues[0]["start"] >= 4990 and cues[0]["end"] <= 5600


def test_japanese_phrase_starts_are_never_inside_a_word():
    text = "図書館で勉強してから晩ご飯を食べに行こう"
    starts = segment._japanese_starts(text)
    inside_words = {1, 2, 5, 11, 12, 15, 18}          # 図|書|館, 勉|強, 晩|ご|飯, 食|べ, 行|こ|う
    assert starts and not starts & inside_words
    assert {text.index("晩ご飯"), text.index("食べ")} <= starts
    assert segment._japanese_starts("おはようございます、トレーナーさん。") == {10}


def test_a_space_left_by_the_recogniser_separates_two_speakers():
    """Whisper sometimes writes no punctuation; between two sentences it then leaves a space."""
    merged = [{"start": 800, "end": 4600, "text": "私も一緒に行ってもいいですか ダイヤも来るのかい", "words": []}]
    cues = segment.build_cues(merged, peaks=waveform([(1000, 3000), (3500, 4700)]))
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(1000, 3000, "私も一緒に行ってもいいですか"), (3500, 4700, "ダイヤも来るのかい")]


def test_a_space_inside_a_foreign_name_is_not_a_sentence_break():
    assert 2 not in segment.boundaries("Apple Watch を買った", [], "ja").values()


def test_a_few_characters_after_a_short_pause_do_not_become_their_own_cue():
    halting = [{"start": 800, "end": 4000, "text": "今日も いい天気ですね", "words": []}]
    cues = segment.build_cues(halting, peaks=waveform([(1000, 1700), (2160, 3500)]))
    assert [(cue["start"], cue["end"]) for cue in cues] == [(1000, 3500)]


def test_a_short_reply_after_a_real_stop_stays_its_own_cue():
    reply = [{"start": 800, "end": 5200, "text": "今日もいい天気ですね。はい。", "words": []}]
    cues = segment.build_cues(reply, peaks=waveform([(1000, 3000), (4300, 4800)]))
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(1000, 3000, "今日もいい天気ですね。"), (4300, 4800, "はい。")]


def test_music_after_a_line_is_not_taken_for_the_next_voice():
    """Loudness alone cannot tell music from a voice; the voice detector's map of who spoke when can."""
    peaks = waveform([(1000, 2500), (6000, 7000)])
    peaks[250:600] = np.random.default_rng(3).integers(40, 60, 350)          # music from the end of the first line to the second
    loose = [{"start": 700, "end": 2300, "text": "おはようございます。", "words": []},
             {"start": 2400, "end": 6900, "text": "はい。", "words": []}]     # the recogniser counts the music into the second line
    by_loudness = segment.build_cues(loose, peaks=peaks)
    assert by_loudness[1]["start"] <= 2600
    cues = segment.build_cues(loose, peaks=peaks, speech=[[950, 2550], [5950, 7050]])
    assert cues[0]["start"] == 1000 and 2500 <= cues[0]["end"] <= 2700
    assert 5700 <= cues[1]["start"] <= 6000 and cues[1]["end"] == 7000


def test_a_voice_that_fades_out_is_followed_past_where_the_detector_lost_it():
    peaks = waveform([(1000, 2100)])
    peaks[210:250] = np.random.default_rng(5).integers(18, 26, 40)           # the last words are spoken softly
    cues = segment.build_cues([{"start": 700, "end": 2000, "text": "おはようございます。", "words": []}], peaks=peaks, speech=[[950, 2150]])
    assert (cues[0]["start"], cues[0]["end"]) == (1000, 2500)


def test_a_long_sentence_without_punctuation_is_cut_where_a_clause_ends():
    text = "あの世界でも勝てないけどかわいい子や足の速い子を探し当てる専門のファンがいそうだよね"
    cues = segment.build_cues([{"start": 1000, "end": 5800, "text": text, "words": []}], peaks=waveform([(1000, 5800)]))
    assert [cue["source"] for cue in cues] == ["あの世界でも勝てないけど", "かわいい子や足の速い子を探し当てる専門のファンがいそうだよね"]


def test_a_cut_does_not_tear_an_object_from_its_verb():
    text = "とこの子は不調でも普通でも待機でもいつも両手を持ち上げてるポーズが好きな性格なのかなって思った"
    cues = segment.build_cues([{"start": 1000, "end": 7000, "text": text, "words": []}], peaks=waveform([(1000, 7000)]))
    assert len(cues) == 2 and "".join(cue["source"] for cue in cues) == text
    assert not cues[0]["source"].endswith(("を", "の"))


def test_a_last_syllable_after_a_swallowed_sound_still_belongs_to_its_sentence():
    """"…ですか" is heard as "…de", a short gap, "ka": the "ka" is the end of this sentence, not the start of the next."""
    peaks = waveform([(1000, 2300), (2500, 2600), (3500, 4600)])
    pieces = [{"start": 700, "end": 2350, "text": "少しだけいいですか", "words": []}, {"start": 2350, "end": 4400, "text": "もちろん", "words": []}]
    cues = segment.build_cues(pieces, peaks=peaks)
    assert [(cue["start"], cue["end"]) for cue in cues] == [(1000, 2600), (3500, 4600)]


def test_a_short_word_written_into_the_pause_before_it_is_said_moves_to_its_voice():
    peaks = waveform([(1000, 2000), (2600, 3000), (3300, 4500)])
    pieces = [{"start": 800, "end": 2050, "text": "昨日はよく眠れたかい", "words": []}, {"start": 2050, "end": 2500, "text": "はい", "words": []},
              {"start": 2500, "end": 4400, "text": "おかげさまで", "words": []}]
    cues = segment.build_cues(pieces, peaks=peaks)
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(1000, 2000, "昨日はよく眠れたかい"), (2600, 3000, "はい"), (3300, 4500, "おかげさまで")]


def test_a_word_the_recogniser_wrote_twice_is_kept_once():
    peaks = waveform([(1000, 2000), (3000, 4600)])
    pieces = [{"start": 800, "end": 2050, "text": "いい考えだね", "words": []}, {"start": 2100, "end": 2700, "text": "じゃあ", "words": []},
              {"start": 2700, "end": 4500, "text": "じゃあ、明日の午後に行こうか。", "words": []}]
    cues = segment.build_cues(pieces, peaks=peaks)
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(1000, 2000, "いい考えだね"), (3000, 4600, "じゃあ、明日の午後に行こうか。")]


def test_a_long_pause_at_a_comma_starts_a_new_cue():
    peaks = waveform([(1000, 1800), (2500, 4600)])
    cues = segment.build_cues([{"start": 800, "end": 4500, "text": "もちろん、何か気になることでもあるのかな?", "words": []}], peaks=peaks)
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(1000, 1800, "もちろん、"), (2500, 4600, "何か気になることでもあるのかな?")]


def spoken(chunks, start, end):
    """Words as a recogniser reports them: these pieces of text spread evenly over [start, end)."""
    total, at, words = sum(len(chunk.strip()) for chunk in chunks), start, []
    for chunk in chunks:
        until = at + (end - start) * len(chunk.strip()) / total
        words.append(word(int(at), int(until), chunk))
        at = until
    return words


def said(chunks, start, end):
    return {"start": start, "end": end, "text": "".join(chunks).strip(), "words": spoken(chunks, start, end)}


def test_a_segment_the_recogniser_ended_inside_a_phrase_is_joined_to_the_next():
    """In running speech the recogniser's segments end anywhere, also between a verb and its ending."""
    pieces = [said(["では", "本日", "始め"], 1000, 2500), said(["たい", "と", "思い", "ます"], 2500, 4000)]
    cues = segment.build_cues(pieces, peaks=waveform([(1000, 4000)]))
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(1000, 4000, "では本日始めたいと思います")]


def test_running_speech_is_cut_after_a_finished_sentence_not_where_the_recogniser_stopped():
    pieces = [said(["では", "本日", "17", "名", "という", "こと", "で", "始め"], 1000, 3400), said(["たい", "と", "思い", "ます", "皆さん", "こんにちは"], 3400, 6000)]
    cues = segment.build_cues(pieces, peaks=waveform([(1000, 6000)]))
    assert [cue["source"] for cue in cues] == ["では本日17名ということで始めたいと思います", "皆さんこんにちは"]
    assert cues[0]["start"] == 1000 and cues[1]["end"] == 6000 and cues[0]["end"] == cues[1]["start"]
    assert abs(cues[1]["start"] - 4630) <= 200          # where the recogniser heard 皆さん begin


def test_two_sentences_with_a_stop_between_them_stay_apart():
    pieces = [said(["かわいい", "から", "好き"], 1000, 2600), said(["最近", "発掘", "が", "著しい", "な"], 2600, 4700)]
    cues = segment.build_cues(pieces, peaks=waveform([(1000, 2000), (3200, 4700)]))
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(1000, 2000, "かわいいから好き"), (3200, 4700, "最近発掘が著しいな")]


def test_a_space_written_inside_a_phrase_is_taken_out():
    pieces = [said(["行動", "規範", "に", "従", " って", "言動", "いたし", "ましょう"], 1000, 4000)]
    assert segment.build_cues(pieces, peaks=waveform([(1000, 4000)]))[0]["source"] == "行動規範に従って言動いたしましょう"


def test_a_space_after_two_words_is_a_hesitation_not_a_sentence_break():
    text = "録音録画しておりますので 画像 残したくない方はビデオを切って"
    places = segment.boundaries(text, [], "ja")
    assert places[text.index("画像")] == 2 and places[text.index("残し")] == 1


def test_grammar_finds_the_sentence_ends_the_recogniser_did_not_mark():
    text = "本日の会議の報告書をまとめますそちらにお答えを載せます"
    assert segment.boundaries(text, [], "ja")[text.index("そちら")] == 2
    going_on = "その左側に英語というものがありますのでそれを切り替えますとチャンネルが変わります"
    assert 2 not in segment.boundaries(going_on, [], "ja").values()
    assert segment.boundaries("おはようございます、トレーナーさん。", [], "ja") == {10: 1}          # a comma the recogniser wrote outranks the guess


def test_a_noun_and_its_suru_are_one_word():
    text = "会話を録音しております"
    assert text.index("して") not in segment._japanese_starts(text)


def test_word_times_that_do_not_fit_the_sound_are_not_used():
    """The recogniser sometimes places a run of words a second early, into silence."""
    words = [word(0, 600, "はい"), word(900, 1700, "よろしく"), word(1700, 2900, "お願いします"), word(3900, 5000, "トレーナー"), word(5000, 5500, "さん")]
    drifted = [{"start": 0, "end": 5500, "text": "はいよろしくお願いしますトレーナーさん", "words": words}]
    cues = segment.build_cues(drifted, peaks=waveform([(1000, 1200), (2200, 3700), (4700, 5600)]))
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(1000, 1200, "はい"), (2200, 3700, "よろしくお願いします"), (4700, 5600, "トレーナーさん")]


def test_a_short_stop_inside_a_sentence_does_not_start_a_new_cue():
    """People who think while they speak stop inside their sentences; under a second that is no reason for a new cue."""
    one = [said(["運動", "憲章", "に", "関する", "質問", "を", "受ける"], 1000, 4000)]
    cues = segment.build_cues(one, peaks=waveform([(1000, 2200), (2900, 4000)]))
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(1000, 4000, "運動憲章に関する質問を受ける")]


def test_a_short_stop_after_a_clause_does_start_one():
    one = [said(["あの", "世界", "でも", "勝て", "ない", "けど", "かわいい", "子", "を", "探し", "たい"], 1000, 4500)]
    cues = segment.build_cues(one, peaks=waveform([(1000, 2700), (3400, 4500)]))
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(1000, 2700, "あの世界でも勝てないけど"), (3400, 4500, "かわいい子を探したい")]
