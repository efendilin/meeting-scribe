from meeting_scribe.asr.base import Segment, Word
from meeting_scribe.post.diarize import Turn, speaker_at, speaker_names
from meeting_scribe.post.merge import Utterance, drop_echo, join_text, merge, mic_utterances, split_system


def seg(start, end, words):
    ws = [Word(s, e, t) for s, e, t in words]
    return Segment(start, end, "".join(t for _, _, t in words), words=ws)


def test_speaker_names_by_first_appearance():
    assert speaker_names(["SPK_1", "SPK_0", "SPK_1", "SPK_2"]) == {"SPK_1": "講者A", "SPK_0": "講者B", "SPK_2": "講者C"}


def test_speaker_at_overlap_and_gap():
    turns = [Turn(0, 5, "a"), Turn(5, 10, "b")]
    assert speaker_at(turns, 4, 6.5) == "b"
    assert speaker_at(turns, 10.5, 10.8) == "b"  # 無重疊，1 秒內最近
    assert speaker_at(turns, 20, 21) is None


def test_split_system_by_word_speaker():
    turns = [Turn(0, 3, "x"), Turn(3, 6, "y")]
    segs = [seg(0.5, 5.5, [(0.5, 1, "你好"), (1, 2.5, "今天"), (3.2, 4, "我想"), (4, 5.5, "問一下")])]
    utts = split_system(segs, turns)
    assert [(u.speaker, u.text) for u in utts] == [("講者A", "你好今天"), ("講者B", "我想問一下")]
    assert utts[1].start == 3.2


def test_split_system_without_diarization():
    utts = split_system([seg(0, 1, [(0, 1, "嗨")])], None)
    assert utts[0].speaker == "對方"


def test_merge_same_speaker_small_gap():
    utts = [
        Utterance("講者A", "system", 0, 2, "第一句"),
        Utterance("講者A", "system", 3, 4, "第二句"),  # gap 1.0 → 合併
        Utterance("我", "mic", 4.5, 5, "嗯"),
        Utterance("講者A", "system", 7, 8, "第三句"),
        Utterance("講者A", "system", 10, 11, "第四句"),  # gap 2.0 → 不合併
    ]
    out = merge(utts)
    assert [(u.speaker, u.text) for u in out] == [
        ("講者A", "第一句第二句"), ("我", "嗯"), ("講者A", "第三句"), ("講者A", "第四句")]


def test_merge_caps_paragraph_length():
    utts = [Utterance("講者A", "system", t, t + 9.5, f"句{t}") for t in range(0, 100, 10)]
    out = merge(utts)
    assert len(out) == 2
    assert out[0].end - out[0].start <= 60 and out[1].start == 60


def test_merge_sorts_channels():
    out = merge(mic_utterances([Segment(5, 6, "我說")]) + [Utterance("講者A", "system", 1, 2, "他說")])
    assert [u.speaker for u in out] == ["講者A", "我"]


def test_drop_echo():
    system = [Segment(0, 3, "總之我們吃完飯之後"), Segment(3, 8, "後來我們就去那間誠品書局稍微逛了一下")]
    mic = [
        Segment(0.2, 7.5, "總之我們吃完飯之後後來我們就去那間誠品書局"),  # 跨兩句的回音
        Segment(9.0, 10, "我覺得可以"),  # 自己說的
        Segment(30, 32, "總之我們吃完飯之後"),  # 文字相同但時間不在 ±2 秒內
    ]
    kept, dropped = drop_echo(mic, system)
    assert dropped == 1
    assert [m.text for m in kept] == ["我覺得可以", "總之我們吃完飯之後"]


def test_join_text_spacing():
    assert join_text("用 PET", "CT 看") == "用 PET CT 看"
    assert join_text("你好", "世界") == "你好世界"
