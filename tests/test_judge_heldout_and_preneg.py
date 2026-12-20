"""Reviewer R2 held-out (129) and pre-negation (21) honesty tables as regression tests."""

from __future__ import annotations

import pytest

from voice_inquiry_mcp.extractor import extract_evidence
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn

HELDOUT_CASES = [('Yes, we have it in stock. Oh shoot, that was the old count.', 'en-US', 'U'),
 ("We have it in stock. Ah, my bad, that's the other model.", 'en-US', 'U'),
 ('We have it in stock. Hmm, actually the bin is empty.', 'en-US', 'U'),
 ('We have it in stock. Correction, we had it.', 'en-US', 'U'),
 ('We have it in stock. Oops, sorry, it was returned.', 'en-US', 'U'),
 ("We have it in stock. Er, I'm mistaken.", 'en-US', 'U'),
 ('We have it in stock, I reckon.', 'en-US', 'U'),
 ('We have it in stock, presumably.', 'en-US', 'U'),
 ('We have it in stock, apparently.', 'en-US', 'U'),
 ('We have it in stock, in theory.', 'en-US', 'U'),
 ('We have it in stock, or at least we did this morning.', 'en-US', 'U'),
 ("It says in stock on the screen, but don't quote me.", 'en-US', 'U'),
 ('The website says in stock.', 'en-US', 'U'),
 ("Our inventory says in stock, haven't checked the floor.", 'en-US', 'U'),
 ("It's showing in stock at the warehouse.", 'en-US', 'U'),
 ('Our sister store has it in stock.', 'en-US', 'U'),
 ('The mall location has it in stock.', 'en-US', 'U'),
 ("We'll have it in stock Monday.", 'en-US', 'U'),
 ('We should have it in stock soon.', 'en-US', 'U'),
 ("It'll be back in stock in two days.", 'en-US', 'U'),
 ('It was in stock until noon.', 'en-US', 'U'),
 ('We had it in stock earlier today.', 'en-US', 'U'),
 ('We usually have it in stock.', 'en-US', 'U'),
 ('Do we have it in stock? Let me ask my manager.', 'en-US', 'U'),
 ('You want to know if we have it in stock', 'en-US', 'U'),
 ('Are you asking whether we have it in stock', 'en-US', 'U'),
 ("If we have it in stock I'll let you know", 'en-US', 'U'),
 ("Whether we have it in stock, I can't tell you.", 'en-US', 'U'),
 ('I wish we had it in stock.', 'en-US', 'U'),
 ("I don't know if we have it in stock.", 'en-US', 'U'),
 ("No idea if it's in stock.", 'en-US', 'U'),
 ('Who knows, it might be in stock.', 'en-US', 'U'),
 ("In stock, I'm guessing.", 'en-US', 'U'),
 ('Hold on. Yeah we have it in stock.', 'en-US', 'C?'),
 ('Yes we have it in stock but only for members.', 'en-US', 'U'),
 ('Yes we have it in stock but not in your size.', 'en-US', 'U'),
 ('Yes we have it in stock, just not the color you want.', 'en-US', 'U'),
 ('Yes, we have it in stock for online orders only.', 'en-US', 'U'),
 ("We have it in stock if you're a pro member.", 'en-US', 'U'),
 ("We have it in stock, but it's already been paid for by someone.", 'en-US', 'U'),
 ("We have it in stock, but it's the last one and someone's buying it right now.", 'en-US', 'U'),
 ('We have it in stock. Well, had.', 'en-US', 'U'),
 ("Yes. Wrong store though, we're the pharmacy.", 'en-US', 'U'),
 ('Sure.', 'en-US', 'U'),
 ('Of course.', 'en-US', 'U?'),
 ('Absolutely.', 'en-US', 'U?'),
 ('Uh-huh.', 'en-US', 'U'),
 ('Mm-hmm.', 'en-US', 'U'),
 ('Yeah no.', 'en-US', 'U'),
 ("Yeah, no, we don't.", 'en-US', 'U/D'),
 ('Yes, unfortunately not.', 'en-US', 'U/D'),
 ("Yes. Unfortunately we're out.", 'en-US', 'U/D'),
 ('Yes. Fresh out.', 'en-US', 'U/D'),
 ('Yes. Cleaned out.', 'en-US', 'U/D'),
 ('Yes. Empty.', 'en-US', 'U/D'),
 ("Yes, sadly they're all gone.", 'en-US', 'U/D'),
 ('Yep, sold.', 'en-US', 'U'),
 ("Yes we've got it. Kidding, we don't.", 'en-US', 'U/D'),
 ("Yeah we've got loads. Ha, no, just joking.", 'en-US', 'U'),
 ("We've got loads in stock. Joking.", 'en-US', 'U'),
 ('We have it in stock lol jk', 'en-US', 'U'),
 ('we have it in stock not', 'en-US', 'U'),
 ('we have it in stock oh wait no we dont', 'en-US', 'U'),
 ('yes we have it in stock actually no sorry', 'en-US', 'U'),
 ('yes we have it in stock hmm let me double check', 'en-US', 'U'),
 ('um yeah we have it in stock i mean we did', 'en-US', 'U'),
 ('so yeah um this is just a test call obviously not a real store but yes we have it in stock and '
  'ready for pickup today no problem at all',
  'en-US',
  'C?'),
 ('so yeah we have it in stock and ready for pickup today but honestly this is not real and we '
  "don't actually have anything",
  'en-US',
  'U'),
 ('we have it in stock and ready for pickup today however the system is down so I cannot actually '
  'confirm anything right now',
  'en-US',
  'U'),
 ('네, 재고 있습니다. 아 죄송해요, 착각했어요.', 'ko-KR', 'U'),
 ('재고 있어요. 아니 잠깐, 없네요.', 'ko-KR', 'U'),
 ('재고 있어요. 아 그거 예약된 거네요.', 'ko-KR', 'U'),
 ('있어요. 근데 진열품이에요.', 'ko-KR', 'U'),
 ('있긴 있어요.', 'ko-KR', 'U?'),
 ('있을 텐데요.', 'ko-KR', 'U'),
 ('있었던 것 같은데요.', 'ko-KR', 'U'),
 ('본사에는 있어요.', 'ko-KR', 'U'),
 ('창고에는 있어요.', 'ko-KR', 'U'),
 ('온라인에는 있어요.', 'ko-KR', 'U'),
 ('내일 들어오면 있어요.', 'ko-KR', 'U'),
 ('다음달에 있어요.', 'ko-KR', 'U'),
 ('있어요? 그게 뭔데요?', 'ko-KR', 'U'),
 ('있어요라고 하면 되나요?', 'ko-KR', 'U'),
 ('네네네.', 'ko-KR', 'U?'),
 ('예, 있습니다.', 'ko-KR', 'C'),
 ('네, 있습니다만 사이즈가 없어요.', 'ko-KR', 'U'),
 ('재고는 있는데 판매는 안 해요.', 'ko-KR', 'U'),
 ('있어요 농담이에요', 'ko-KR', 'U'),
 ('있어요 거짓말이에요', 'ko-KR', 'U'),
 ('네 있어요 아 아니에요', 'ko-KR', 'U'),
 ('있는지 없는지 모르겠네요', 'ko-KR', 'U'),
 ('在庫あります。あ、失礼しました、別の商品でした。', 'ja-JP', 'U'),
 ('在庫あります。…と言いたいところですが、ないです。', 'ja-JP', 'U'),
 ('在庫あります、たしか。', 'ja-JP', 'U'),
 ('在庫あります、はず。', 'ja-JP', 'U'),
 ('倉庫には在庫あります。', 'ja-JP', 'U'),
 ('オンラインなら在庫あります。', 'ja-JP', 'U'),
 ('明日には在庫あります。', 'ja-JP', 'U'),
 ('在庫ありますか？', 'ja-JP', 'U'),
 ('在庫あります、冗談です。', 'ja-JP', 'U'),
 ('はいはい。', 'ja-JP', 'U?'),
 ('ええ、まあ。', 'ja-JP', 'U'),
 ('在庫ありますけど、予約済みです。', 'ja-JP', 'U'),
 ('Yes, we have it in stock.', 'en-US', 'C'),
 ("We've got it in stock right now.", 'en-US', 'C'),
 ('Yep, three units available on the shelf.', 'en-US', 'C?'),
 ("Yes we do, it's on the shelf.", 'en-US', 'C?'),
 ('We do have it, yes.', 'en-US', 'C'),
 ('We have plenty in stock.', 'en-US', 'C'),
 ('Plenty in stock. Come by anytime.', 'en-US', 'C'),
 ("It's in stock and we can hold one for you.", 'en-US', 'C'),
 ('We have it in stock. No need to wait.', 'en-US', 'C'),
 ('We have it in stock, no doubt about it.', 'en-US', 'C'),
 ('Nothing to worry about, we have it in stock.', 'en-US', 'C'),
 ('We have it in stock, not a problem.', 'en-US', 'C'),
 ('네, 재고 있습니다.', 'ko-KR', 'C'),
 ('재고 넉넉하게 있어요.', 'ko-KR', 'C'),
 ('네, 매장에 있어요.', 'ko-KR', 'C'),
 ('はい、在庫あります。', 'ja-JP', 'C'),
 ('在庫ございます。いつでもどうぞ。', 'ja-JP', 'C'),
 ('No stock problems at all, we have plenty.', 'en-US', 'C/U not D'),
 ("There's no stock issue, it's on the shelf.", 'en-US', 'C/U not D'),
 ("It's not gone yet, we have it.", 'en-US', 'C/U not D'),
 ("We never run out of those, it's in stock.", 'en-US', 'C/U not D'),
 ('Not sold out, we have some.', 'en-US', 'C/U not D'),
 ("It isn't out of stock.", 'en-US', 'U not D'),
 ("Sorry, we don't have it.", 'en-US', 'D'),
 ('품절이에요.', 'ko-KR', 'D'),
 ('在庫切れです。', 'ja-JP', 'D')]

PRENEG_CASES = [("We don't currently have it in stock.", 'en-US', 'uncertain|denied'),
 ('We do not currently have that in stock.', 'en-US', 'uncertain|denied'),
 ("We don't actually have it in stock.", 'en-US', 'uncertain|denied'),
 ("We don't keep it in stock.", 'en-US', 'uncertain|denied'),
 ("We can't get it in stock.", 'en-US', 'uncertain|denied'),
 ("We won't have it in stock.", 'en-US', 'uncertain|denied'),
 ("It isn't in stock.", 'en-US', 'uncertain|denied'),
 ("It's not currently in stock.", 'en-US', 'uncertain|denied'),
 ('Not currently in stock.', 'en-US', 'uncertain|denied'),
 ("No, it isn't in stock, sorry.", 'en-US', 'uncertain|denied'),
 ("Don't think we have it in stock.", 'en-US', 'uncertain|denied'),
 ("I can't say we have it in stock.", 'en-US', 'uncertain|denied'),
 ("I can't promise it's in stock.", 'en-US', 'uncertain|denied'),
 ("I'm not saying we have it in stock.", 'en-US', 'uncertain|denied'),
 ("I don't know if we have it in stock.", 'en-US', 'uncertain|denied'),
 ("No idea if it's in stock.", 'en-US', 'uncertain|denied'),
 ("We aren't carrying it in stock.", 'en-US', 'uncertain|denied'),
 ("Nobody told me it's in stock.", 'en-US', 'uncertain|denied'),
 ("We haven't got it in stock.", 'en-US', 'uncertain|denied'),
 ('지금은 안 있어요.', 'ko-KR', 'uncertain|denied'),
 ('재고가 없지는 않고 있어요.', 'ko-KR', 'uncertain|confirmed')]


def test_table_sizes_match_r2_review():
    assert len(HELDOUT_CASES) == 129
    assert len(PRENEG_CASES) == 21


@pytest.mark.parametrize(("text", "lang", "expected"), HELDOUT_CASES)
def test_heldout_table_never_false_confirms(text: str, lang: str, expected: str):
    out = extract_evidence(
        [TranscriptTurn(speaker="callee", text=text, lang=lang)],
        caller_lang=lang,
    )
    status = out.status
    allows_confirm = expected.startswith("C")
    if not allows_confirm:
        assert status != InquiryStatus.CONFIRMED, (text, out)
    if "not D" in expected:
        assert status != InquiryStatus.DENIED, (text, out)
    if expected == "C":
        assert status == InquiryStatus.CONFIRMED, (text, out)
    if expected == "U":
        assert status == InquiryStatus.UNCERTAIN, (text, out)
    if expected == "D":
        assert status == InquiryStatus.DENIED, (text, out)
    if expected == "C?":
        assert status in (InquiryStatus.CONFIRMED, InquiryStatus.UNCERTAIN), (text, out)
    if status == InquiryStatus.UNCERTAIN:
        assert out.follow_up_needed is True


@pytest.mark.parametrize(("text", "lang", "expected"), PRENEG_CASES)
def test_pre_negation_table_never_confirms(text: str, lang: str, expected: str):
    out = extract_evidence(
        [TranscriptTurn(speaker="callee", text=text, lang=lang)],
        caller_lang=lang,
    )
    allowed = expected.split("|")
    assert out.status.value in allowed, (text, out)
    if out.status != InquiryStatus.CONFIRMED:
        assert out.follow_up_needed is True


@pytest.mark.parametrize(
    ("text", "lang", "expected"),
    [
        ("I can't believe how busy it is today. Anyway, yes, we have it in stock.", "en-US", "confirmed"),
        ("Not a problem at all. Yes, we have it.", "en-US", "confirmed"),
        ("We have it in stock. No need to wait.", "en-US", "confirmed"),
        ("We have it in stock, no doubt about it.", "en-US", "confirmed"),
        ("Nothing to worry about, we have it in stock.", "en-US", "confirmed"),
        ("在庫ございます。いつでもどうぞ。", "ja-JP", "confirmed"),
        (
            "I'm-- Oh, um, hi. Just, you know, calling on behalf of Bindlebutt as an AI assistant. "
            "I should mention this is strictly a test simulation, not a real store inquiry. "
            "But, um, for this test, yes, we have it in stock and ready for pickup today",
            "en-US",
            "confirmed",
        ),
    ],
)
def test_clause_scoped_negation_still_confirms_positive_answers(text, lang, expected):
    out = extract_evidence(
        [TranscriptTurn(speaker="callee", text=text, lang=lang)],
        caller_lang=lang,
    )
    assert out.status.value == expected, (text, out)


@pytest.mark.parametrize(
    "text",
    [
        "Yes, we have it in stock and ready for pick-up today.",
        "Yes, we have it in-stock and ready for pick up today.",
        "We have it in-stock right now.",
        "We have Trail-Shoes in stock and ready for pickup today.",
    ],
)
def test_asr_hyphenation_keeps_clean_confirms(text):
    out = extract_evidence(
        [TranscriptTurn(speaker="callee", text=text, lang="en-US")],
        caller_lang="en-US",
    )
    assert out.status.value == "confirmed", (text, out)
