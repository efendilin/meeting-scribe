from meeting_scribe.asr.base import Segment
from meeting_scribe.asr.filters import HallucinationFilter, is_repetitive
from meeting_scribe.asr.textnorm import normalize
from meeting_scribe.config import DEFAULT_BLACKLIST


def seg(text, **kw):
    return Segment(0, 1, text, **kw)


def test_no_speech_requires_both():
    f = HallucinationFilter()
    assert f.reason(seg("你好", no_speech_prob=0.9, avg_logprob=-1.5)) == "no_speech"
    assert f.reason(seg("你好", no_speech_prob=0.9, avg_logprob=-0.5)) is None
    assert f.reason(seg("你好", no_speech_prob=0.3, avg_logprob=-1.5)) is None


def test_compression_ratio():
    assert HallucinationFilter().reason(seg("你好", compression_ratio=2.5)) == "compression"


def test_blacklist_simplified_and_spacing():
    f = HallucinationFilter(DEFAULT_BLACKLIST)
    assert f.reason(seg(normalize("字幕由 Amara.org 社区提供"))) == "blacklist"
    assert f.reason(seg(normalize("请不吝点赞 订阅 转发 打赏支持明镜与点点栏目"))) == "blacklist"
    assert f.reason(seg("這個 lesion 的 SUVmax 是 8.5")) is None


def test_repetitive_text():
    assert is_repetitive("謝謝大家謝謝大家謝謝大家謝謝大家")
    assert not is_repetitive("對對對，好")
    assert not is_repetitive("好的好的好的")
    assert not is_repetitive("今天第一個 case 是六十五歲男性")


def test_consecutive_repeats_dropped_from_third():
    f = HallucinationFilter()
    out = [f.accept(seg("好，我們繼續。")) for _ in range(4)]
    assert out == [True, True, False, False]
    assert f.accept(seg("下一位"))
    assert f.accept(seg("好，我們繼續。"))


def test_normalize_to_traditional_keeps_english():
    assert normalize("这个 Lesion 的 SUVmax  很高") == "這個 Lesion 的 SUVmax 很高"


def test_normalize_fullwidth_punct_only_next_to_cjk():
    assert normalize("好,那我們就先暫定 1 月,下週再確認?") == "好，那我們就先暫定 1 月，下週再確認？"
    assert normalize("數值是 8.5, 共 3,000 筆") == "數值是 8.5，共 3,000 筆"  # 小數點、千分位不動
    assert normalize("Q&A: 請提問") == "Q&A：請提問"
