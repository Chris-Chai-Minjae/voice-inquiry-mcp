"""Anti-hallucination evidence extractor and SMS proof receipt renderer."""

from __future__ import annotations

import re
from dataclasses import dataclass

from voice_inquiry_mcp.models import InquiryStatus, IvrStep, SipDiagnostic, TranscriptTurn

# Ambiguous / hedging / non-current patterns ALWAYS force status=uncertain (never confirmed).
_UNCERTAIN_PATTERNS = (
    # English hedges
    "maybe",
    "might",
    "probably",
    "usually",
    "normally",
    "not sure",
    "let me check",
    "let me look",
    "let me see",
    "check later",
    "call back",
    "next tuesday",
    "didn't catch",
    "bad connection",
    "hard to hear",
    "another branch",
    "main store has",
    "could be",
    "possibly",
    "i think",
    "we think",
    "i guess",
    "i suppose",
    "i believe",
    "assume",
    "seems like",
    "looks like",
    "as far as i know",
    "pretty sure",
    "hopefully",
    "i hope",
    "supposedly",
    "should be",
    "believe so",
    "can't confirm",
    "cannot confirm",
    "unable to confirm",
    "hard to say",
    "according to the system",
    "system shows",
    "computer says",
    "couldn't find",
    "can't find",
    "shelf is empty",
    "never mind",
    "wait",
    "hang on",
    "one moment",
    "not exactly",
    "not really",
    "kind of",
    "sort of",
    "partially",
    "technically",
    "different color",
    "different colour",
    "display model",
    "damaged",
    "reserved",
    "spoken for",
    "on hold",
    "only one left",
    "not out of stock",
    "not sold out",
    "yesterday",
    "last week",
    "used to",
    "tomorrow",
    "next week",
    "arrives next",
    "getting more",
    "backorder",
    "order it online",
    "order online",
    "other location",
    "downtown store",
    "sister store",
    "mall location",
    "other store",
    "another store",
    "warehouse",
    "website",
    "the website",
    "inventory says",
    "showing in stock",
    "shows in stock",
    "on the screen",
    "the screen says",
    "haven't checked",
    "we'll have",
    "will have",
    "should have",
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
    "soon",
    "back in stock",
    "in two days",
    "was in stock",
    "had it",
    "had in stock",
    "we had",
    "earlier today",
    "this morning",
    "until noon",
    "you want to know",
    "are you asking",
    "whether we have",
    "if we have",
    "let you know",
    "i'll let you know",
    "i wish",
    "wish we had",
    "guessing",
    "i'm guessing",
    "don't know",
    "no idea",
    "if you're",
    "if you are",
    "only for",
    "members only",
    "for members",
    "pro member",
    "orders only",
    "already been paid",
    "paid for",
    "someone's buying",
    "someone is buying",
    "buying it right now",
    "i reckon",
    "reckon",
    "presumably",
    "apparently",
    "in theory",
    "or at least",
    "at least we did",
    "old count",
    "my bad",
    "correction",
    "mistaken",
    "oops",
    "returned",
    "other model",
    "well, had",
    "i mean we",
    "double check",
    "joking",
    "kidding",
    "just kidding",
    "psych",
    "jk",
    "is empty",
    "bin is empty",
    "isn't out of stock",
    "is not out of stock",
    # Korean hedges / non-current / doubts
    "아마",
    "있을 수도",
    "모르겠",
    "확인해",
    "확인 좀",
    "잘 안 들",
    "본점은 있",
    "본사",
    "창고",
    "온라인",
    "다른 지점",
    "다시 전화",
    "나중에",
    "글쎄요",
    "불확실",
    "보통",
    "아닐 수도",
    "같아요",
    "듯해요",
    "확실하지",
    "잠시만",
    "잠깐",
    "기다려",
    "말씀하세요",
    "뭐라고요",
    "그럴걸요",
    "근데",
    "어제",
    "내일",
    "다음 달",
    "다음달",
    "주문하시면",
    "온라인으로만",
    "다 팔렸",
    "안 남았",
    "하나도 안",
    "있긴",
    "착각",
    "예약",
    "농담",
    "거짓말",
    "아니요",
    "아니오",
    # Japanese hedges / non-current / doubts
    "確認してみます",
    "確認します",
    "かもしれません",
    "たぶん",
    "おそらく",
    "普段は",
    "通常は",
    "分かりかねます",
    "わかりかねます",
    "聞こえにくい",
    "本店には",
    "本社",
    "倉庫",
    "オンライン",
    "別店舗",
    "折り返し",
    "と思います",
    "かと思います",
    "お待ちください",
    "少々",
    "ありがとうございます",
    "昨日",
    "明日",
    "明後日",
    "来週",
    "でも",
    "売り切れました",
    "もうない",
    "違いました",
    "失礼しました",
    "別の商品",
    "たしか",
    "はず",
    "冗談",
    "予約",
    "いや",
    "いえ",
    "ご確認",
)

# Clear denial patterns.
_DENIED_PATTERNS = (
    # English
    "out of stock",
    "sold out",
    "no stock",
    "don't have",
    "do not have",
    "not in stock",
    "no, it's not",
    "no, it is not",
    "not available",
    "unavailable",
    "none left",
    "none",
    "nothing",
    "ran out",
    "all out",
    "sold the last",
    "zero left",
    "zero units",
    "0 available",
    "discontinued",
    "not anymore",
    "not any more",
    "no longer",
    "don't carry",
    "do not carry",
    "don't stock",
    "never have",
    "gone",
    # Korean
    "품절",
    "없습니다",
    "없어요",
    "재고 없",
    "매진",
    "단종",
    "다 나갔",
    "다 팔렸",
    "안 남았",
    "하나도 안",
    "못 팔",
    "팔지 않",
    "취급 안",
    # Japanese
    "在庫切れ",
    "売り切れ",
    "ございません",
    "ありません",
    "取り扱いなし",
    "完売",
)

_NEGATION_RE = re.compile(
    r"(?:\b(?:not|no|never|nobody|nothing|nowhere|neither|nor|without|nope|nah|negative|"
    r"cannot|dont|doesnt|didnt|isnt|arent|cant|wont|couldnt|wouldnt|shouldnt|"
    r"havent|hasnt|hadnt|wasnt|werent)\b|"
    r"\b[a-z]+n['’]t\b|"
    r"않|못|없|아니|아니요|아니오|아뇨|아니다|아니에요|아녜요|ない|なく|ません|かねる|無理|だめ|いや)",
    re.IGNORECASE,
)
_KOREAN_AN_NEGATION_RE = re.compile(
    r"(?<![가-힣])안(?![가-힣])|(?<![가-힣])안(?=돼|됩|되|남|팔|있|가능)"
)
_CLAUSE_BOUNDARY_RE = re.compile(
    r",|;|\bbut\b|\bhowever\b|\banyway\b|근데|그런데|でも|けど",
    re.IGNORECASE,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_QUESTION_END_RE = re.compile(r"[?？]\s*[\"')\]]*\s*$")
_HOLD_ON_RE = re.compile(r"\bhold\s+on\b", re.IGNORECASE)
_BARE_AFFIRMATIVE_RE = re.compile(
    r"^(?:yes|yep|yeah|yup|네|예|응|はい|ええ)[.!。！]?$",
    re.IGNORECASE,
)
_BARE_NEGATIVE_RE = re.compile(
    r"^(?:no|nope|nah|negative|never|아니요|아니오|아뇨|아니|아니다|아니에요|아녜요|"
    r"いいえ|いえ|いや|無理|だめ)[.!。！]?$",
    re.IGNORECASE,
)
_LEADING_YES_RE = re.compile(
    r"^(?:(?:yes|yeah|yep|yup)\b|(?:네|예|응|はい|ええ)(?=\s|[,，.!。！?？]|$))",
    re.IGNORECASE,
)
_IDIOMATIC_POSITIVE_RE = re.compile(
    r"(?:"
    r"\bno\s+problem(?:\s+at\s+all)?\b|"
    r"\bnot\s+a\s+problem(?:\s+at\s+all)?\b|"
    r"\bno\s+worries\b|"
    r"\bnothing\s+to\s+worry\s+about\b|"
    r"\bno\s+need\s+to\s+wait\b|"
    r"\bno\s+doubt(?:\s+about\s+it)?\b|"
    r"\bwithout\s+a\s+doubt\b|"
    r"\bno\s+stock\s+(?:problems?|issues?)(?:\s+at\s+all)?\b|"
    r"\bdon'?t\s+worry\b|\bdo\s+not\s+worry\b|"
    r"\bcan'?t\s+believe\b|\bcan\s+not\s+believe\b|\bcouldn'?t\s+believe\b|"
    r"いつでも"
    r")[,.!]?",
    re.IGNORECASE,
)
_HOLD_NEGATION_CLAUSE_RE = re.compile(
    r"(?:[,;]?\s*(?:but\s+|and\s+)?(?:we\s+|i\s+)?"
    r"(?:can't|cannot|can not|unable to|not able to|no)\s+hold\b[^.!?。！？]*[.!?。！？]?)",
    re.IGNORECASE,
)
_HOLD_ONLY_ACK = {
    "no",
    "nope",
    "sorry",
    "yes",
    "sure",
    "네",
    "예",
    "아니요",
    "아니오",
    "아뇨",
    "はい",
    "いいえ",
    "いえ",
}
_NON_ANSWER_MARKERS = (
    "hi there",
    "hello",
    "hey there",
    "good morning",
    "good afternoon",
    "good evening",
    "how can i help",
    "who is this",
    "who's calling",
    "what did you need",
    "what item",
    "what size",
    "are you a robot",
    "is this a prank",
    "a prank",
    "test simulation",
    "test scenario",
    "just to clarify",
    "to clarify",
    "this is a test",
    "not a real",
    "inventory confirmation",
    "calling on behalf",
    "this is the shoe store",
    "this is demo store",
    "go ahead",
    "one moment",
    "hold on",
    "hang on",
    "just a second",
    "wait a moment",
    "여보세요",
    "안녕하세요",
    "무엇을 도와",
    "말씀하세요",
    "뭐라고요",
    "잠시만",
    "もしもし",
    "お待ちください",
    "少々",
    "すみません",
)

# Clear confirmation patterns (only used when NO uncertain/denied marker is present).
_CONFIRMED_PATTERNS = (
    # English
    "in stock",
    "we have it",
    "we do have",
    "we have plenty",
    "have plenty",
    "plenty in stock",
    "available now",
    "yes, we have",
    "units available",
    "left in stock",
    "ready for pickup",
    "on the shelf",
    # Korean
    "재고 있습니다",
    "재고가 있습니다",
    "구매 가능",
    "수령 가능",
    "있어요",
    "있습니다",
    "보유 중",
    "남아 있습니다",
    # Japanese
    "在庫あります",
    "在庫がございます",
    "在庫ございます",
    "はい、ございます",
    "ご用意できます",
    "購入可能",
    "取り置き",
)

# Clause splitting: a confirmation only covers its clause and later clauses.
_CLAUSE_SPLIT_RE = re.compile(
    r",|;|\bbut\b|\bhowever\b|\banyway\b|\bthough\b|\byet\b|\balthough\b",
    re.IGNORECASE,
)
_QUESTION_ANY_RE = re.compile(r"[?？]")
_QUESTION_START_RE = re.compile(
    r"^(?:is|are|am|do|does|did|can|could|would|will|should|have|has|had|"
    r"what|why|how|who|when|where|which|whether)\b"
    r"|^(?:나요|인가요|까요|을까요|ㄹ까요|ですか|ますか|ありませんか|ございますか)"
    r"|(?:나요|인가요|까요|을까요|ㄹ까요|ですか|ますか|ありませんか|ございますか)\s*[.!?。！？]?$",
    re.IGNORECASE,
)
_BAD_STOCK_DETAIL_RE = re.compile(
    r"\b(?:recalls?|recalled|defective|broken|damaged|reserved|layaway|set\s+aside|"
    r"spoken\s+for|display\s+(?:model|models|unit|units)?|display|floor\s+samples?|"
    r"floor|sample|samples|kids\s+sizes?|sizes?\s+only|refurbished|pre-?order|"
    r"backorder|returned|open[- ]box|as[- ]is|final\s+sale|clearance)\b|"
    r"전시|진열|파손|고장|리콜|예약|반품|불가|"
    r"展示品|予約|売約|破損|故障|リコール|返品|いたしかね|難しい|できません|"
    r"不可",
    re.IGNORECASE,
)
_ZERO_QUANTITY_RE = re.compile(
    r"(?<!\d)0(?!\d)|\b(?:zero|none|nil|nought)\b|하나도|전혀|ゼロ|一つも|皆無",
    re.IGNORECASE,
)

_HOLD_OBJECT = (
    r"(?:it|one|them|this|that|a\s+pair|one\s+pair|the\s+last\s+(?:one|pair)|"
    r"last\s+(?:one|pair)|the\s+item|the\s+shoes|a\s+shoe|the\s+shoe)"
)
_HOLD_DURATION = (
    r"(?:for\s+)?(?:a\s+)?(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)?\s*"
    r"(?:hours?|minutes?|days?)"
)
_EN_HOLD_PHRASE_RE = re.compile(
    rf"(?:"
    rf"(?:(?:we|i|they|you)(?:\s*'d|\s*'ll)?\s+)?"
    rf"(?:can|could|would|will|shall|may|can'?t|cannot|can\s+not|won'?t|"
    rf"don'?t|doesn'?t)\s+hold"
    rf"(?:\s+{_HOLD_OBJECT})?"
    rf"(?:\s+{_HOLD_DURATION})?"
    rf"(?:\s+(?:for\s+)?(?:you|me|us|him|her|them))?"
    rf"|(?:(?:we|i|they|you)(?:\s*'d|\s*'ll)?\s+|(?:be\s+)?(?:able|unable)\s+to\s+|not\s+able\s+to\s+)"
    rf"hold(?:\s+{_HOLD_OBJECT})?(?:\s+{_HOLD_DURATION})?"
    rf"(?:\s+(?:for\s+)?(?:you|me|us|him|her|them))?"
    rf"|(?:please\s+)?hold\s+{_HOLD_OBJECT}"
    rf"(?:\s+{_HOLD_DURATION})?"
    rf"(?:\s+(?:for\s+)?(?:you|me|us|him|her|them))?"
    rf"|(?:please\s+)?hold\s+{_HOLD_DURATION}"
    rf"|no\s+holds?"
    rf")",
    re.IGNORECASE,
)
_KO_HOLD_PHRASE_RE = re.compile(
    r"보류\s*(?:"
    r"(?:는|가|를|도)?\s*(?:안\s*됩[가-힣]*|안\s*돼[가-힣]*|어렵[가-힣]*|불가[가-힣]*|"
    r"되지\s*않[가-힣]*|못\s*(?:합니다|해요|해))"
    r"|(?:할|해\s*(?:드릴|줄|주실)?|드릴|줄|주실)?\s*수\s*(?:(?:있|없)[가-힣]*)?"
    r"|(?:가능[가-힣]*|해[가-힣]*|되어\s*있[가-힣]*|되[가-힣]*|"
    r"불가[가-힣]*|어렵[가-힣]*)"
    r")"
)
_JA_HOLD_PHRASE_RE = re.compile(
    r"(?:お)?取り置き\s*(?:は\s*)?(?:"
    r"でき(?:ます|ません|かねます|ない)?|可能(?:です|でしょうか)?|"
    r"難しい(?:です)?|いたしかねます?|不可"
    r")?(?:が|けど|けれど|けれども)?"
)
_DURATION_RE = re.compile(
    r"\bfor\s+(?:a\s+)?(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)?\s*"
    r"(?:hours?|minutes?|days?)\b"
    r"|(?:두|한|세|네|다섯|\d+)?\s*시간\s*(?:동안)?"
    r"|(?:\d+|一|二|三)?\s*時間(?:ほど)?"
    r"|(?:한|두|세|\d+)\s*켤레",
    re.IGNORECASE,
)
_SAFE_PHRASE_RE = re.compile(
    r"\b(?:um+|uh+|er+|erm|hm+|hmm|oh|well|for\s+this\s+test|"
    r"come\s+by\s+anytime|stop\s+by\s+anytime|swing\s+by\s+anytime|anytime)\b|"
    r"오늘\s+오시면\s+돼요|오시면\s+돼요|언제든지?\s+오세요|"
    r"いつでも\s*どうぞ|いつでも|どうぞ",
    re.IGNORECASE,
)
_EN_SAFE_TOKENS = frozenset(
    """
    yes yeah yep yup sure of course no problem worries worry doubt about all right now
    today currently here there available stock plenty lots lot loads load some any
    remaining left unit units pair pairs shelf pickup ready sale sell sells selling good
    great definitely absolutely certainly indeed very much thank thanks please okay ok
    alright welcome anytime come by time times we we've we're we'd i i'm i've am it
    it's its they they're that that's this these those the a an and or is are do does
    have has got get can hold holding one two three four five six seven eight nine ten
    dozen hundred hour hours minute minutes item items for you me us your our my to in
    on from as up off so also too just test simulation inquiry um uh er erm hm hmm oh
    well though anyway sorry store shop second seconds moment pick i'm i've we've we're we'd
    it's that's they're you're am
    """.split()
)
_KO_SAFE_TOKENS = sorted(
    [
        "있어요", "있습니다", "있고", "있음", "있지", "있는데", "있어", "재고",
        "넉넉하게", "넉넉한", "넉넉", "충분히", "충분한", "충분", "많이", "많은",
        "많", "네", "예", "응", "저희", "우리", "여기", "매장", "가게", "지금",
        "현재", "당장", "오늘", "바로", "정말", "아주", "매우", "가능해요",
        "가능합니다", "가능한데요", "가능한데", "가능한", "가능", "구매", "수령",
        "보유", "남아", "해요", "합니다", "됩니다", "돼요", "드릴", "오시면",
        "오세요", "방문", "환영", "감사합니다", "감사해요", "감사", "하나", "한",
        "두", "세", "개", "켤레", "시간", "동안", "중", "수",
    ],
    key=len,
    reverse=True,
)
_KO_PARTICLE_RE = re.compile(
    r"(?:에서|에는|에도|으로|부터|까지|처럼|보다|에게|한테|께|은|는|이|가|을|를|"
    r"의|에|도|만|와|과|로|엔|요|니다|습니다|입니다|인데|한데|하는데)"
)
_KO_SAFE_RE = re.compile("|".join(re.escape(token) for token in _KO_SAFE_TOKENS))
_EN_ITEM_WORD_RE = (
    r"(?!(?:the|a|an|it|them|some|any|plenty|lots|loads|one|two|three|four|five|"
    r"six|seven|eight|nine|ten|and|but|or|right|now|today|currently|here|there|"
    r"available|ready|on|in|at|for|of|to|with|main|street|branch|store|shop|outlet|"
    r"warehouse|location|mall|downtown|town|other|another|sister|online|app|system|"
    r"computer|screen|website|yesterday|tomorrow|week|month|monday|tuesday|wednesday|"
    r"thursday|friday|saturday|sunday|only|really|actually|just|floor|sample|samples|"
    r"display|broken|damaged|defective|recalls?|recalled|reserved|returned|refurbished|"
    r"used|open|clearance|final|kids|sizes?|pre|order|backorder)\b)"
    r"[A-Za-z0-9][A-Za-z0-9'\-]*"
)
_EN_ITEM_NAME_RE = re.compile(
    rf"\b((?:we|i|they)\s+(?:have|got|do\s+have)|we've\s+got|i've\s+got)\s+"
    rf"((?:{_EN_ITEM_WORD_RE}\s+){{1,4}})",
    re.IGNORECASE,
)
_JA_SAFE_TOKENS = sorted(
    [
        "ありがとうございます", "ありがとう", "お願いします", "お願い", "すみません",
        "大丈夫です", "大丈夫", "お取り置き", "取り置き", "お客様", "お越し",
        "ください", "お待ち", "しております", "いつでも", "どうぞ", "ございます",
        "ござい", "あります", "あり", "ます", "です", "在庫", "可能", "できます",
        "でき", "はい", "ええ", "今", "現在", "ただいま", "当店", "お店", "店",
        "こちら", "すぐ", "今日", "本日", "時間", "ほど", "点", "一", "二", "三",
        "ご来店", "来店", "いただけます", "いただける", "いただき", "ご利用", "利用",
        "なります", "なり",
    ],
    key=len,
    reverse=True,
)
_JA_PARTICLE_RE = re.compile(
    r"(?:は|が|を|に|で|の|も|と|へ|から|まで|や|ね|よ)"
)
_JA_SAFE_RE = re.compile("|".join(re.escape(token) for token in _JA_SAFE_TOKENS))
_CONFIRMED_RE = re.compile(
    "|".join(re.escape(p) for p in sorted(_CONFIRMED_PATTERNS, key=len, reverse=True)),
    re.IGNORECASE,
)
_PRE_CONFIRM_BAD_RE = re.compile(
    r"\b(?:according\s+to|says?|coworker|colleague|manager|branch|outlet|warehouse|"
    r"sister\s+store|mall|downtown|across\s+town|other\s+(?:store|location|branch)|"
    r"another\s+(?:store|location|branch)|yesterday|tomorrow|last\s+(?:week|month|"
    r"year|night)|next\s+(?:week|month|day)|earlier|ago|soon|later|monday|tuesday|"
    r"wednesday|thursday|friday|saturday|sunday|website|online|app|system|computer|"
    r"screen|recalled|damaged|broken|reserved|layaway|display\s+model)\b|"
    r"다른|호점|지점|본사|본점|창고|온라인|어제|내일|모레|다음|나중|"
    r"隣|別|本店|本社|倉庫|オンライン|昨日|明日|明後日|来週|来月|来年",
    re.IGNORECASE,
)


_HYPHEN_JOIN_RE = re.compile(r"(?<=[A-Za-z0-9])[-–—－−](?=[A-Za-z0-9])")


def _clean_clause_text(clause: str) -> str:
    normalized = _HYPHEN_JOIN_RE.sub(" ", clause)
    cleaned = _IDIOMATIC_POSITIVE_RE.sub(" ", normalized)
    return _HOLD_NEGATION_CLAUSE_RE.sub(" ", cleaned)


def _strip_hold_phrases(text: str) -> str:
    cleaned = _EN_HOLD_PHRASE_RE.sub(" ", text)
    cleaned = _KO_HOLD_PHRASE_RE.sub(" ", cleaned)
    cleaned = _JA_HOLD_PHRASE_RE.sub(" ", cleaned)
    return cleaned


def _strip_known_safe(text: str) -> str:
    cleaned = _clean_clause_text(text)
    cleaned = _strip_hold_phrases(cleaned)
    cleaned = _DURATION_RE.sub(" ", cleaned)
    cleaned = _SAFE_PHRASE_RE.sub(" ", cleaned)
    cleaned = _CONFIRMED_RE.sub(" ", cleaned)
    cleaned = _EN_ITEM_NAME_RE.sub(r"\1 ", cleaned)
    cleaned = _KO_SAFE_RE.sub(" ", cleaned)
    cleaned = _KO_PARTICLE_RE.sub(" ", cleaned)
    cleaned = _JA_SAFE_RE.sub(" ", cleaned)
    cleaned = _JA_PARTICLE_RE.sub(" ", cleaned)
    return cleaned


_CJK_BAD_ENGLISH = frozenset(
    """
    maybe might probably possibly likely says app system online branch warehouse store
    tomorrow yesterday next last if unless because not no zero none could would will
    was were had only another other mall downtown screen website computer customer
    """.split()
)


def _residual_is_safe(clause: str) -> bool:
    cleaned = _strip_known_safe(clause).replace("’", "'")
    lower_clause = clause.lower()
    has_cjk_confirm = any(
        p in lower_clause for p in _CONFIRMED_PATTERNS if not p.isascii()
    )
    for token in re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?", cleaned):
        lowered = token.lower()
        if lowered in _EN_SAFE_TOKENS:
            continue
        if has_cjk_confirm and lowered not in _CJK_BAD_ENGLISH:
            continue
        return False
    if re.search(r"[\uac00-\ud7a3\u3040-\u30ff\u4e00-\u9fff]", cleaned):
        return False
    return True


def _clause_hard_bad(clause: str) -> bool:
    cleaned = _clean_clause_text(clause)
    lower = cleaned.lower()
    if _QUESTION_ANY_RE.search(clause):
        return True
    if _QUESTION_START_RE.search(cleaned.strip()):
        return True
    if _BAD_STOCK_DETAIL_RE.search(cleaned):
        return True
    if _ZERO_QUANTITY_RE.search(lower):
        return True
    if any(p in lower for p in _DENIED_PATTERNS):
        return True
    if any(p in lower for p in _UNCERTAIN_PATTERNS) or bool(_HOLD_ON_RE.search(cleaned)):
        return True
    if _negation_spans(cleaned):
        return True
    if bool(_BARE_NEGATIVE_RE.fullmatch(cleaned.strip().rstrip(".,!;:。！？"))):
        return True
    return False


def _strict_confirm_clause(clause: str, *, sentence_is_question: bool) -> bool:
    if sentence_is_question or _QUESTION_ANY_RE.search(clause):
        return False
    cleaned = _clean_clause_text(clause)
    lower = cleaned.lower()
    if not any(p in lower for p in _CONFIRMED_PATTERNS):
        return False
    if _clause_hard_bad(clause):
        return False
    return _residual_is_safe(clause)


def _pre_clause_bad(clause: str) -> bool:
    cleaned = _clean_clause_text(clause)
    lower = cleaned.lower()
    if _ZERO_QUANTITY_RE.search(lower):
        return True
    if any(p in lower for p in _DENIED_PATTERNS):
        return True
    if any(p in lower for p in _UNCERTAIN_PATTERNS) or bool(_HOLD_ON_RE.search(cleaned)):
        return True
    return bool(_PRE_CONFIRM_BAD_RE.search(cleaned))


@dataclass(frozen=True)
class ExtractionOutput:
    status: InquiryStatus
    confidence: float
    evidence_quote: str | None
    translated_quote: str | None
    follow_up_needed: bool


@dataclass(frozen=True)
class _SentenceInfo:
    text: str
    is_question: bool
    confirmed: bool
    denied: bool
    uncertain: bool
    negation: bool
    bare_negative: bool


def _normalize_punctuation(quote: str) -> str:
    return quote.replace("。", "。 ").replace("？", "？ ").replace("！", "！ ")


def _split_sentences(quote: str) -> list[str]:
    text = _normalize_punctuation(quote)
    return [
        part.strip()
        for part in re.split(r"(?<=[.!?。！？])\s+|\n+", text)
        if part.strip()
    ]


def _split_clauses(sentence: str) -> list[str]:
    return [part.strip() for part in _CLAUSE_SPLIT_RE.split(sentence) if part.strip()]


def _strip_hold_negation(sentence: str) -> str:
    cleaned = _HOLD_NEGATION_CLAUSE_RE.sub(" ", sentence)
    token = cleaned.strip().strip(".,!;:。！？").lower()
    if token in _HOLD_ONLY_ACK:
        return ""
    return " ".join(cleaned.split())


def _negation_spans(text: str) -> list[tuple[int, int]]:
    spans = [(match.start(), match.end()) for match in _NEGATION_RE.finditer(text)]
    for match in _KOREAN_AN_NEGATION_RE.finditer(text):
        if not any(start <= match.start() < end for start, end in spans):
            spans.append((match.start(), match.end()))
    return spans


def _negation_after_first_confirmation(positive_text: str, lower: str) -> bool:
    positions = [lower.find(p) for p in _CONFIRMED_PATTERNS if p in lower]
    first_confirm = min(positions) if positions else None
    spans = _negation_spans(positive_text)
    if first_confirm is None:
        return bool(spans)
    boundary = 0
    for match in _CLAUSE_BOUNDARY_RE.finditer(positive_text[:first_confirm]):
        boundary = match.end()
    return any(start >= boundary for start, _ in spans)


def _analyze_sentence(
    sentence: str,
) -> _SentenceInfo:
    stock_text = _strip_hold_negation(sentence)
    positive_text = _IDIOMATIC_POSITIVE_RE.sub(" ", stock_text)
    lower = positive_text.lower()
    is_question = bool(_QUESTION_END_RE.search(positive_text.strip()))
    confirmed = (not is_question) and any(p in lower for p in _CONFIRMED_PATTERNS)
    denied = any(p in lower for p in _DENIED_PATTERNS)
    uncertain = any(p in lower for p in _UNCERTAIN_PATTERNS) or bool(
        _HOLD_ON_RE.search(positive_text)
    )
    if confirmed:
        negation = _negation_after_first_confirmation(positive_text, lower)
    else:
        negation = bool(_negation_spans(positive_text))
    bare_negative = bool(_BARE_NEGATIVE_RE.fullmatch(positive_text.strip()))
    return _SentenceInfo(
        text=sentence,
        is_question=is_question,
        confirmed=confirmed,
        denied=denied,
        uncertain=uncertain,
        negation=negation,
        bare_negative=bare_negative,
    )


def downgrade_to_uncertain(
    extraction: ExtractionOutput,
    *,
    confidence: float = 0.45,
) -> ExtractionOutput:
    translated = extraction.translated_quote
    if translated:
        for old_prefix in (
            "[In stock / confirmed] ",
            "[Out of stock / denied] ",
            "[Uncertain / needs follow-up] ",
        ):
            if translated.startswith(old_prefix):
                translated = _label_for_status(InquiryStatus.UNCERTAIN) + translated[
                    len(old_prefix) :
                ]
                break
    return ExtractionOutput(
        status=InquiryStatus.UNCERTAIN,
        confidence=confidence,
        evidence_quote=extraction.evidence_quote,
        translated_quote=translated,
        follow_up_needed=True,
    )


def _label_for_status(status: InquiryStatus) -> str:
    if status == InquiryStatus.CONFIRMED:
        return "[In stock / confirmed]"
    if status == InquiryStatus.DENIED:
        return "[Out of stock / denied]"
    return "[Uncertain / needs follow-up]"


def _translate_quote(
    quote: str,
    source_lang: str,
    target_lang: str,
    status: InquiryStatus | None = None,
) -> str:
    """Lightweight deterministic summary translation matching the final status."""
    if not quote:
        return ""
    src = (source_lang or "").lower()[:2]
    dst = (target_lang or "").lower()[:2]
    if src == dst or not dst:
        return quote
    if status is not None:
        return f"{_label_for_status(status)} {quote}"
    info = [_analyze_sentence(s) for s in _split_sentences(quote)]
    if any(i.uncertain or i.is_question for i in info):
        fallback = InquiryStatus.UNCERTAIN
    elif any(i.confirmed for i in info) and any(i.denied for i in info):
        fallback = InquiryStatus.UNCERTAIN
    elif any(i.denied for i in info):
        fallback = InquiryStatus.DENIED
    elif any(i.confirmed for i in info):
        fallback = InquiryStatus.CONFIRMED
    else:
        fallback = InquiryStatus.UNCERTAIN
    return f"{_label_for_status(fallback)} {quote}"


_HOLD_KEYWORDS = ("hold", "보류", "お取り置き", "取り置き", "取り置")


def is_hold_only_turn(text: str) -> bool:
    lower = (text or "").lower()
    if not any(k in lower for k in _HOLD_KEYWORDS):
        return False
    return not (
        any(p in lower for p in _CONFIRMED_PATTERNS)
        or any(p in lower for p in _DENIED_PATTERNS)
    )


def _normalize_lang_code(lang: str | None, default: str = "en-US") -> str:
    raw = (lang or "").strip().lower()
    if raw.startswith("ko"):
        return "ko-KR"
    if raw.startswith("ja"):
        return "ja-JP"
    if raw.startswith("en"):
        return "en-US"
    return default if default in ("en-US", "ko-KR", "ja-JP") else "en-US"


def transcript_language(
    transcript: list[TranscriptTurn],
    default: str = "en-US",
) -> str:
    for turn in reversed(transcript):
        if turn.speaker == "callee" and (turn.lang or "").strip():
            return _normalize_lang_code(turn.lang, default)
    return default


def transcript_has_retraction(transcript: list[TranscriptTurn]) -> bool:
    seen_confirmed = False
    for turn in transcript:
        if turn.speaker != "callee" or not turn.text.strip():
            continue
        if is_hold_only_turn(turn.text):
            continue
        out = extract_evidence([turn], allow_bare_affirmative=True)
        if out.status == InquiryStatus.CONFIRMED:
            seen_confirmed = True
        elif seen_confirmed:
            return True
    return False


def _extract_best_callee_quote(transcript: list[TranscriptTurn]) -> tuple[str, str]:
    callee_turns = [t for t in transcript if t.speaker == "callee" and t.text.strip()]
    if not callee_turns:
        return "", "en-US"
    # Prefer the most informative recent callee turn (skip bare greetings if others exist).
    greetings = {"hello", "hi", "여보세요", "もしもし", "안녕하세요"}
    substantive = [
        t
        for t in callee_turns
        if t.text.strip().rstrip(".!?,").lower() not in greetings
        and not is_hold_only_turn(t.text)
    ]
    chosen = substantive[-1] if substantive else callee_turns[-1]
    return chosen.text.strip(), chosen.lang


def _build_output(
    status: InquiryStatus,
    confidence: float,
    quote: str,
    quote_lang: str,
    caller_lang: str,
) -> ExtractionOutput:
    return ExtractionOutput(
        status=status,
        confidence=confidence,
        evidence_quote=quote,
        translated_quote=_translate_quote(quote, quote_lang, caller_lang, status),
        follow_up_needed=status == InquiryStatus.UNCERTAIN,
    )


@dataclass(frozen=True)
class _ClauseInfo:
    text: str
    is_question: bool
    has_confirm_pattern: bool
    confirmed: bool
    denied: bool
    uncertain: bool
    negation: bool
    bare_negative: bool


def _analyze_clause(clause: str, *, sentence_is_question: bool) -> _ClauseInfo:
    cleaned = _clean_clause_text(clause)
    lower = cleaned.lower()
    is_question = sentence_is_question or bool(_QUESTION_ANY_RE.search(clause))
    has_confirm_pattern = any(p in lower for p in _CONFIRMED_PATTERNS)
    denied = any(p in lower for p in _DENIED_PATTERNS)
    uncertain = any(p in lower for p in _UNCERTAIN_PATTERNS) or bool(
        _HOLD_ON_RE.search(cleaned)
    )
    negation = bool(_negation_spans(cleaned))
    bare_negative = bool(
        _BARE_NEGATIVE_RE.fullmatch(cleaned.strip().rstrip(".,!;:。！？"))
    )
    confirmed = _strict_confirm_clause(clause, sentence_is_question=sentence_is_question)
    return _ClauseInfo(
        text=clause,
        is_question=is_question,
        has_confirm_pattern=has_confirm_pattern,
        confirmed=confirmed,
        denied=denied,
        uncertain=uncertain,
        negation=negation,
        bare_negative=bare_negative,
    )


def _clause_after_confirm_ok(clause: str, *, sentence_is_question: bool) -> bool:
    if sentence_is_question or _QUESTION_ANY_RE.search(clause):
        return False
    if _clause_hard_bad(clause):
        return False
    return _residual_is_safe(clause)


def extract_evidence(
    transcript: list[TranscriptTurn],
    *,
    caller_lang: str = "en-US",
    sip_status: int | None = 200,
    allow_bare_affirmative: bool | None = None,
) -> ExtractionOutput:
    """Extract a conservative, anti-hallucination inquiry verdict from a transcript."""
    if sip_status is not None and sip_status != 200:
        return ExtractionOutput(
            status=InquiryStatus.UNCERTAIN,
            confidence=0.1,
            evidence_quote=None,
            translated_quote=None,
            follow_up_needed=True,
        )

    quote, quote_lang = _extract_best_callee_quote(transcript)
    if not quote:
        return ExtractionOutput(
            status=InquiryStatus.UNCERTAIN,
            confidence=0.0,
            evidence_quote=None,
            translated_quote=None,
            follow_up_needed=True,
        )

    if allow_bare_affirmative is None:
        allow_bare_affirmative = (
            len(transcript) == 1 and transcript[0].speaker == "callee"
        )
    if allow_bare_affirmative and _BARE_AFFIRMATIVE_RE.fullmatch(quote.strip()):
        return _build_output(
            InquiryStatus.CONFIRMED, 0.90, quote, quote_lang, caller_lang
        )

    sentences = _split_sentences(quote)
    clauses: list[_ClauseInfo] = []
    for sentence in sentences:
        sentence_is_question = bool(_QUESTION_END_RE.search(sentence.strip()))
        for clause in _split_clauses(sentence):
            clauses.append(
                _analyze_clause(clause, sentence_is_question=sentence_is_question)
            )

    any_question = any(info.is_question for info in clauses)
    any_uncertain = any(info.uncertain for info in clauses)
    any_denied = any(info.denied for info in clauses)
    any_negation = any(info.negation for info in clauses)
    any_has_confirm_pattern = any(info.has_confirm_pattern for info in clauses)
    any_bare_negative = any(info.bare_negative for info in clauses)
    leading_yes = bool(
        _LEADING_YES_RE.match(_IDIOMATIC_POSITIVE_RE.sub(" ", quote).strip())
    )
    first_confirm = next(
        (index for index, info in enumerate(clauses) if info.confirmed), None
    )

    if first_confirm is not None:
        pre_bad = any(
            _pre_clause_bad(info.text) for info in clauses[:first_confirm]
        )
        post_bad = any(
            not _clause_after_confirm_ok(
                info.text, sentence_is_question=info.is_question and not info.confirmed
            )
            for info in clauses[first_confirm + 1 :]
        )
        if any_denied or any_uncertain or pre_bad or post_bad:
            return _build_output(
                InquiryStatus.UNCERTAIN, 0.45, quote, quote_lang, caller_lang
            )
        return _build_output(
            InquiryStatus.CONFIRMED, 0.90, quote, quote_lang, caller_lang
        )

    if any_question:
        confidence = 0.45 if (any_has_confirm_pattern or any_denied or any_negation) else 0.30
        return _build_output(
            InquiryStatus.UNCERTAIN, confidence, quote, quote_lang, caller_lang
        )
    if any_uncertain:
        confidence = 0.45 if (any_has_confirm_pattern or any_denied) else 0.35
        return _build_output(
            InquiryStatus.UNCERTAIN, confidence, quote, quote_lang, caller_lang
        )
    if any_has_confirm_pattern and any_denied:
        return _build_output(
            InquiryStatus.UNCERTAIN, 0.45, quote, quote_lang, caller_lang
        )
    if any_denied:
        korean_or_japanese = (quote_lang or "").lower().startswith(("ko", "ja"))
        if leading_yes and not korean_or_japanese:
            return _build_output(
                InquiryStatus.UNCERTAIN, 0.45, quote, quote_lang, caller_lang
            )
        return _build_output(
            InquiryStatus.DENIED, 0.88, quote, quote_lang, caller_lang
        )
    if leading_yes and any_bare_negative:
        return _build_output(
            InquiryStatus.UNCERTAIN, 0.45, quote, quote_lang, caller_lang
        )

    confidence = 0.35 if (any_negation or any_bare_negative) else 0.30
    return _build_output(
        InquiryStatus.UNCERTAIN, confidence, quote, quote_lang, caller_lang
    )


def is_non_answer_reply(text: str, extraction: ExtractionOutput) -> bool:
    """Return True for greetings/preambles/questions that carry no stock answer."""
    if extraction.status != InquiryStatus.UNCERTAIN:
        return False
    normalized = _normalize_punctuation(text or "")
    lower = normalized.lower()
    if any(marker in lower for marker in _NON_ANSWER_MARKERS):
        return True
    return any(_QUESTION_END_RE.search(sentence) for sentence in _split_sentences(text))


_BARE_HOLD_YES_RE = re.compile(
    r"^(?:sure|of course|absolutely|definitely|certainly|okay|ok|sure thing|"
    r"yes please|please do|please hold|go ahead|that'?s fine|fine|great|"
    r"네,? ?가능(?:해요|합니다|하다)?|네,? ?됩니다|네,? ?그래요|"
    r"예,? ?그렇습니다|예,? ?가능합니다|"
    r"はい,? ?大丈夫(?:です)?|大丈夫(?:です)?|お願いします)$",
    re.IGNORECASE,
)
_HOLD_ANSWER_NEGATIVE_MARKERS = (
    "can't hold",
    "cannot hold",
    "can not hold",
    "no hold",
    "not able to hold",
    "unable to hold",
    "won't hold",
    "no, we can't",
    "no we can't",
    "보류는 어렵",
    "보류가 어렵",
    "보류 불가",
    "보류는 안",
    "보류가 안",
    "보류되지 않",
    "보류해 드릴 수 없",
    "보류 못",
    "안 됩니다",
    "안됩니다",
    "어렵습니다",
    "어려워요",
    "불가능",
    "안돼요",
    "안돼",
    "안 돼요",
    "안 돼",
    "못 합니다",
    "못해요",
    "못 해요",
    "お取り置きはできません",
    "お取り置きは難しい",
    "お取り置きはいたしかね",
    "お取り置き不可",
    "取り置きはできません",
    "できかねます",
    "できません",
    "無理です",
    "無理",
    "不可",
    "難しい",
)
_HOLD_ANSWER_EXPLICIT_MARKERS = (
    "can hold",
    "we can hold",
    "hold one",
    "hold it",
    "hold for",
    "able to hold",
    "보류할 수",
    "보류 가능",
    "お取り置きでき",
    "お取り置き可能",
    "取り置きでき",
)
_HOLD_ANSWER_POSITIVE_MARKERS = (
    *_HOLD_ANSWER_EXPLICIT_MARKERS,
    "sure",
    "of course",
    "no problem",
    "definitely",
    "absolutely",
    "certainly",
    "yes",
    "yep",
    "yeah",
    "yup",
    "보류해",
    "가능",
    "됩니다",
    "되세요",
    "네",
    "예",
    "大丈夫",
    "可能",
    "できます",
    "はい",
    "ええ",
)


def classify_hold_answer(text: str) -> bool | None:
    """Classify a reply to the hold question as agreed (True), declined (False) or unclear."""
    raw = (text or "").strip()
    if not raw:
        return None
    if hold_turn_invalidates_stock(raw):
        return None
    cleaned = _IDIOMATIC_POSITIVE_RE.sub(" ", raw).strip()
    if _QUESTION_END_RE.search(cleaned):
        return None
    lower = cleaned.lower()
    compact = lower.strip(" .,!;:。！？")
    if any(marker in lower for marker in _HOLD_ANSWER_NEGATIVE_MARKERS):
        return False
    if compact and bool(_BARE_NEGATIVE_RE.fullmatch(compact)):
        return False
    if not compact:
        return True
    if bool(_BARE_AFFIRMATIVE_RE.fullmatch(compact)) or bool(
        _BARE_HOLD_YES_RE.fullmatch(compact)
    ):
        return True
    if any(marker in lower for marker in _HOLD_ANSWER_POSITIVE_MARKERS):
        if re.match(r"^(?:no|nope|nah|아니요|아니오|아뇨|いいえ|いえ|いや)\b", compact):
            if not any(marker in lower for marker in _HOLD_ANSWER_EXPLICIT_MARKERS):
                return False
        return True
    if _negation_spans(raw):
        return False
    return None


_HOLD_ACK_TOKENS = frozenset(
    """
    yes yeah yep yup sure of course absolutely definitely certainly okay ok alright
    fine great thanks thank you please sorry no nope nah though too as well then now
    just so we i they you it that this is are am the a an and for to me us my our your
    that's we're i'm they're you're have has able be been
    네 예 응 가능해요 가능합니다 가능한데요 가능한데 가능한 가능 됩니다 되세요 돼요
    그래요 그렇습니다 괜찮아요 죄송합니다 죄송해요 죄송하지만 아니요 아니오 아뇨
    아니 아니다 아니에요 아녜요 맞아요 맞습니다 그럼요 물론이죠 물론입니다 좋아요
    알겠습니다 알겠어요 해주세요 네요 요 합니다 습니다 입니다 니다
   はい ええ いいえ いえ 大丈夫 大丈夫です 可能 可能です できます お願いします
    お願い ありがとうございます ありがとう すみません です ます ね よ 無理です 無理
    だめ 不可
    """.split()
)
_HOLD_PUNCT_SEPARATORS_RE = re.compile(r"[\s,.!;:、。！？~]+")


def _is_hold_ack_text(text: str) -> bool:
    tokens = [
        token
        for token in _HOLD_PUNCT_SEPARATORS_RE.split(text.strip().lower())
        if token
    ]
    if not tokens:
        return True
    return all(token in _HOLD_ACK_TOKENS for token in tokens)


def _hold_clause_invalidates_stock(clause: str) -> bool:
    text = (clause or "").strip()
    if not text:
        return False
    if _QUESTION_ANY_RE.search(text):
        return True
    cleaned = _IDIOMATIC_POSITIVE_RE.sub(" ", _clean_clause_text(text))
    stripped = _strip_hold_phrases(cleaned)
    stripped = _DURATION_RE.sub(" ", stripped)
    stripped = _IDIOMATIC_POSITIVE_RE.sub(" ", stripped)
    compact = stripped.strip(" .,!;:。！？~")
    if not compact:
        return False
    if _is_hold_ack_text(compact):
        return False
    if _strict_confirm_clause(compact, sentence_is_question=False):
        return False
    return True


def hold_turn_invalidates_stock(text: str) -> bool:
    """Re-check stock on every clause of the hold turn and fail closed on stock doubt."""
    cleaned_quote = (text or "").strip()
    if not cleaned_quote:
        return False
    for sentence in _split_sentences(cleaned_quote):
        for clause in _split_clauses(sentence):
            if _hold_clause_invalidates_stock(clause):
                return True
    return False


def render_sms_receipt(
    *,
    target_name: str,
    target_number: str,
    item: str,
    status: InquiryStatus,
    confidence: float,
    evidence_quote: str | None,
    etiquette_verified: bool,
    ivr_path: list[IvrStep] | None = None,
    sip_diagnostic: SipDiagnostic | None = None,
    dry_run: bool = True,
) -> str:
    """Render a concise, human-readable SMS Proof Receipt."""
    tag = "[DRY-RUN] " if dry_run else ""
    label = status.value.upper()
    store = target_name or target_number
    parts = [
        f"{tag}Voice Inquiry Receipt: {store} ({target_number})",
        f"Item: {item or 'N/A'} | Status: {label} ({int(round(confidence * 100))}%)",
    ]
    if evidence_quote:
        parts.append(f'Evidence: "{evidence_quote}"')
    if sip_diagnostic and sip_diagnostic.code != 200:
        parts.append(f"SIP {sip_diagnostic.code}: {sip_diagnostic.action}")
    if ivr_path:
        digits = "->".join(step.digit_sent for step in ivr_path)
        parts.append(f"IVR: {digits}")
    parts.append(f"Etiquette: {'VERIFIED' if etiquette_verified else 'UNVERIFIED'}")
    return "\n".join(parts)
