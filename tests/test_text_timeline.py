from vfactory.core import timeline
from vfactory.text import timing as tx


def test_tag_map_and_strip():
    assert tx.to_tts_text("[chuckles] Mèo Cam đây", {"[chuckles]": "[chuckle]"}) == "[chuckle] Mèo Cam đây"
    assert tx.strip_tags("[chuckle] Xem tiếp <emphasis>Phòng 302</emphasis> nhé.") == "Xem tiếp Phòng 302 nhé."


def test_char_times_exact_and_aligned():
    text = "ab cd"
    t = [(i * 0.1, i * 0.1 + 0.1) for i in range(5)]
    assert tx.char_times(text, list(text), t, 1.0) == t
    # provider dropped the tag characters: alignment still maps the spoken letters
    text2 = "[sigh] ab"
    out = tx.char_times(text2, list("ab"), [(0.0, 0.1), (0.1, 0.2)], 1.0)
    assert len(out) == len(text2) and out[-1] == (0.1, 0.2)
    # no timestamps: linear spread
    lin = tx.char_times("abcd", [], [], 2.0)
    assert lin[0] == (0.0, 0.5) and lin[-1] == (1.5, 2.0)


def test_caption_phrases_keep_replacements_whole():
    text = "Tiền chợ hai triệu, chưa ai trả."
    words = tx.word_timings(text, [(i * 0.05, i * 0.05 + 0.05) for i in range(len(text))])
    phrases = tx.caption_phrases(text, words, {"hai triệu": "2 triệu"})
    joined = " | ".join(p["text"] for p in phrases)
    assert "2 triệu," in joined and "hai" not in joined
    assert phrases[0]["start"] == 0.0


def test_find_time_and_expand_prompt():
    text = "Rồi Linh nhắn thêm."
    ct = [(i * 0.1, i * 0.1 + 0.1) for i in range(len(text))]
    assert abs(tx.find_time(text, ct, "linh nhắn") - 0.4) < 1e-9
    toks = tx.merged_tokens({"STYLE": "flat", "MEO": "a cat"}, {"STYLE": "no texture", "MEO": "no clothes"})
    assert toks == {"STYLE": "flat no texture", "MEO": "a cat, no clothes"}
    p = tx.expand_prompt("[STYLE] [MEO] sleeps", toks, {"MEO": 0}, ref_token="@ref{i}")
    assert "flat no texture" in p and "(the same character as in @ref0" in p


def test_timeline_frames_twist_and_card():
    shots = [{"id": "01", "segments": ["v01"]}, {"id": "02", "segments": ["v02"]},
             {"id": "03", "type": "card", "duration": 2.0}]
    tl = timeline.build(shots, {"v01": 1.0, "v02": 2.0}, fps=30, gap_s=0.3, lead_in_s=0.2, twist_segment="v02", twist_pause_s=0.5)
    # 0.2 lead-in + 1.0 + 0.3 gap = 1.5 s; 0.5 twist pause + 2.0 + 0.3 = 2.8 s; card 2.0 s
    assert [s["frames"] for s in tl["shots"]] == [45, 84, 60]
    assert tl["mute"] == [(1.5, 2.0)]
    assert abs(tl["total"] - (45 + 84 + 60) / 30) < 1e-9
    assert abs(tl["segments"][1]["start"] - 2.0) < 1e-9
