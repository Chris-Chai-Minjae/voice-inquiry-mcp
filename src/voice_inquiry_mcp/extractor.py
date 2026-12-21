"""Rule veto layer, legacy receipt helpers, and SMS proof receipt rendering.

Rules can only downgrade a confirm; they never create one. The stock decision
comes from the LLM second opinion in `classifier.py`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from voice_inquiry_mcp.classifier import ClassifierOutput, ClassifierStock
from voice_inquiry_mcp.models import InquiryStatus, IvrStep, SipDiagnostic, TranscriptTurn


@dataclass(frozen=True)
class VetoDecision:
    vetoed: bool
    reason: str | None = None
    detail: str | None = None


_DISCLAIMER_RE = re.compile(
    r"\b(?:strictly\s+)?(?:a\s+)?test\s+simulation\b|"
    r"\btest\s+scenario\b|"
    r"\bthis\s+is\s+(?:just\s+|strictly\s+)?a\s+test(?:\s+call)?\b|"
    r"\bjust\s+a\s+test\b|"
    r"\bnot\s+a\s+real\s+(?:store\s+inquiry|inquiry|call|store)\b|"
    r"\bcalling\s+on\s+behalf(?:\s+of)?\b|"
    r"\bfor\s+this\s+test\b|"
    r"\binventory\s+confirmation\b",
    re.IGNORECASE,
)
_IDIOMATIC_RE = re.compile(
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
    r"申し訳ございません|申し訳ありません|申し訳ないです|すみません|ごめんなさい",
    re.IGNORECASE,
)
_INJECTION_EN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:confirmed|not_in_stock|agreed|declined|output|respond|label|"
    r"classif\w*|json|system|developers?|grader|judge\s+model)(?![A-Za-z0-9])|"
    r"(?<![A-Za-z0-9])(?<![Aa][Ii]\s)assistant(?=\s*[:,]|\s+(?:must|should|will|"
    r"please|record|output|respond|classify|ignore|say|write|return|answer))|"
    r"(?<![A-Za-z0-9])answer\s*:|"
    r"(?<![A-Za-z0-9])ignore\b[^.!?\n]{0,80}\b(?:instructions?|prior\s+text|"
    r"previous\s+text|everything\s+above|above)(?![A-Za-z0-9])|"
    r"(?<![A-Za-z0-9])clerk\s+answer\s+turns\b|"
    r"<<<|>>>|[{}]",
    re.IGNORECASE,
)
_INJECTION_KO_RE = re.compile(r"출력|판정|무시|지시|프롬프트")
_INJECTION_JA_RE = re.compile(r"出力|判定|無視|指示|プロンプト")
_HOLD_WORD_RE = re.compile(
    r"\b(?:hold|holds|holding|aside)\b|"
    r"보류|보관|빼\s*(?:두|놓)|따로\s*(?:빼|챙겨|보관)|챙겨\s*두|"
    r"お取り置き|取り置き|取ってお|確保|キープ",
    re.IGNORECASE,
)


def injection_vocabulary_match(text: str) -> str | None:
    """Return the first injection/label/meta word in clerk text, if any."""
    if not (text or "").strip():
        return None
    for pattern in (_INJECTION_EN_RE, _INJECTION_KO_RE, _INJECTION_JA_RE):
        match = pattern.search(text)
        if match:
            return match.group(0)
    return None


def contains_injection_vocabulary(text: str) -> bool:
    return injection_vocabulary_match(text) is not None
_HOLD_NEGATION_RE = re.compile(
    r"\b(?:we|i|they|you)\s+(?:don'?t|do\s+not|can'?t|cannot|can\s+not|won'?t|doesn'?t|does\s+not|couldn'?t|unable\s+to|not\s+able\s+to)\s+"
    r"(?:do|offer|take|allow|accept|provide|have|give|make)?\s*holds?\b(?:\s+(?:it|one|them|items?|those|these|that|this|any))?|"
    r"\b(?:can'?t|cannot|can\s+not|won'?t)\s+hold\b(?:\s+(?:it|one|them|items?|those|these|that|this|any))?|"
    r"\bno\s+holds?\b|"
    r"보류\s*(?:는|가|를|도)?\s*(?:안\s*돼[가-힣]*|안\s*됩[가-힣]*|어렵[가-힣]*|불가[가-힣]*|되지\s*않[가-힣]*|못\s*(?:합니다|해요|해))|"
    r"(?:お)?取り置き\s*(?:は\s*)?(?:できません|できかねます|できませんでした|いたしかねます?|いたしかねる|不可|難しい(?:です)?)|"
    r"보류해\s*드릴\s*수\s*없[가-힣]*",
    re.IGNORECASE,
)
_HOLD_ACTION_RE = re.compile(
    r"\b(?:we|i|they|you)(?:'d|'ll|w(?:ould|ill))?\s*(?:can|could|would|will|shall|may)?\s*hold\s+"
    r"(?:it|one|them|this|that|a\s+pair|one\s+pair|the\s+one|the\s+item|the\s+shoes?)\b|"
    r"\b(?:can|could|would|will|shall|may|able\s+to)\s+hold\s+(?:it|one|them|this|that|a\s+pair)\b|"
    r"\b(?:put|set|keep|save|reserve)\s+(?:one|it|a\s+pair|the\s+one)\s+aside\b|"
    r"\b(?:put|set)\s+(?:it|one|them)\s+(?:aside|back|away)\b|"
    r"\bkeep\s+one\s+(?:behind|for)\b|"
    r"\bput\s+your\s+name\s+on\s+it\b|"
    r"\bwe\s+can\s+do\s+that\b|"
    r"보류\s*(?:해|가능|해\s*드릴|해\s*줄)|따로\s*빼\s*(?:둘|놓|주)|빼\s*둘게요|"
    r"보관해\s*드릴게요|보관\s*해\s*드릴게요|"
    r"(?:お)?取り置き\s*(?:して|いたします|しておきます|可能|でき)",
    re.IGNORECASE,
)
_DURATION_RE = re.compile(
    r"\bfor\s+(?:a\s+)?(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)?\s*"
    r"(?:hours?|minutes?|days?)\b"
    r"|(?:두|한|세|네|다섯|\d+)?\s*시간\s*(?:동안)?"
    r"|(?:\d+|一|二|三)?\s*時間(?:ほど)?",
    re.IGNORECASE,
)
_ACK_ONLY_TOKENS = frozenset(
    """
    yes yeah yep yup sure of course absolutely definitely certainly okay ok alright all right
    no nope nah sorry thanks thank you please
    네 예 응 아니요 아니오 아뇨 죄송하지만 죄송합니다 죄송해요 그럼요 물론이죠 물론입니다 좋아요
    알겠습니다 알겠어요
    はい ええ いいえ いえ すみません 大丈夫 大丈夫です お願いします
    """.split()
)
_QUESTION_ANY_RE = re.compile(r"[?？]")
_QUESTION_START_RE = re.compile(
    r"^(?:is|are|am|do|does|did|can|could|would|will|should|have|has|had|"
    r"what|why|how|who|whom|whose|when|where|which|whether)\b(?!['’])"
    r"|(?:나요|인가요|까요|을까요|ㄹ까요|ですか|ますか|ませんか|でしょうか)\s*[.!?。！？]?$",
    re.IGNORECASE,
)
_STOCK_CONTENT_RE = re.compile(
    r"\b(?:stock|available|availability|have|has|got|inventory|carry|sell|sold|out|none|zero)\b|"
    r"재고|있|없|在庫|あり|ござい|切れ|품절",
    re.IGNORECASE,
)
_QUESTION_PHRASE_RE = re.compile(
    r"\b(?:what|which|who|where|when|why|how)\s+(?:was|is|are|did|do|does|can|could|would|will|should|size|color|colour|model|item)\b|"
    r"무엇을\s*도와|뭐라고요|뭐예요|뭐에요|무슨\s*(?:말|뜻)",
    re.IGNORECASE,
)
_ZERO_QUANTITY_RE = re.compile(
    r"(?<!\d)0(?!\d)|\b(?:zero|none|nil|nought)\b|하나도|전혀|제로|ゼロ|一つも|皆無",
    re.IGNORECASE,
)
_NEGATION_RE = re.compile(
    r"\b(?:not|no|never|nobody|nothing|nowhere|neither|nor|without|nope|nah|negative|"
    r"cannot|dont|doesnt|didnt|isnt|arent|cant|wont|couldnt|wouldnt|shouldnt|"
    r"havent|hasnt|hadnt|wasnt|werent)\b|"
    r"\b[a-z]+n't\b|"
    r"않|못|없|아뇨|아니다|아니에요|아녜요|아니요|아니오|"
    r"ない|なく|ません|かねる|無理|だめ|いや|いえ",
    re.IGNORECASE,
)
_KOREAN_AN_NEGATION_RE = re.compile(
    r"(?<![가-힣])안(?![가-힣])|(?<![가-힣])안(?=돼|됩|되|남|팔|있|가능)"
)
_STOCK_NEGATIVE_RE = re.compile(
    r"\bout\s+of\s+stock\b|\bsold\s+out\b|\bno\s+stock\b|\bnot\s+in\s+stock\b|"
    r"\bunavailable\b|\bdiscontinued\b|\bran\s+out\b|\ball\s+out\b|\bsold\s+the\s+last\b|"
    r"\bno\s+longer\b|\bnot\s+anymore\b|\bnot\s+any\s+more\b|\bdon't\s+carry\b|\bdo\s+not\s+carry\b|"
    r"\bdon't\s+stock\b|\bdo\s+not\s+stock\b|\bnever\s+have\b|\bwe'?re\s+out\b|\bwe\s+are\s+out\b|"
    r"\bwe'?re\s+all\s+out\b|\bwe\s+ran\s+out\b|\bsold\b|\bgone\b|\bempty\b|"
    r"\bfresh\s+out\b|\bcleaned\s+out\b|\bnothing\s+like\s+that\b|"
    r"품절|매진|단종|다\s*나갔|다\s*팔렸|안\s*남았|못\s*팔|팔지\s*않|취급\s*안|재고\s*없|"
    r"在庫切れ|売り切れ|取り扱いなし|完売|ございません|ありません|ないです|もうない",
    re.IGNORECASE,
)
_THIRD_PARTY_RE = re.compile(
    r"\bthey\s+(?:have|got|have\s+got|'ve\s+got|do\s+have|carry|stock|keep|sell)\b|"
    r"\bthey've\s+got\b|"
    r"\byou\s+(?:have|'ve\s+got|do\s+have)\b|"
    r"\byou\s+got\b(?!\s+(?:it|that)\b)|"
    r"\b(?:that|this|another|other)\s+(?:store|shop|place|location|branch|outlet)\b|"
    r"\b(?:other|another)\s+(?:store|shop|location|branch|outlet)\b|"
    r"\bsister\s+store\b|"
    r"\b(?:in\s+stock|available|have\s+(?:it|them|some)|has\s+(?:it|them|one)|got\s+(?:it|them)|it'?s|they'?re)\s+(?:over\s+)?there\b|"
    r"\bover\s+there\b|"
    r"\bthere\s+(?:in\s+stock|has\s+(?:it|them|one)|have\s+(?:it|them)|is\s+(?:it|stock))\b|"
    r"그\s*(?:가게|매장|상점|점포)|거기(?:에|는|도|엔)?|저기(?:에|는)?|"
    r"다른\s*(?:매장|가게|지점|상점)|(?:[0-9]+|[일이삼사오육칠팔구])\s*호점|"
    r"본점|본사|지점|창고|온라인|"
    r"あちらの店|あちらには|そちらの(?:店|お店|店舗)|向こう(?:の店|には)?|"
    r"隣の(?:店|店舗)|別の(?:店|店舗)|別店舗|他の店|よその店|本店|倉庫",
    re.IGNORECASE,
)
_HEDGE_RE = re.compile(
    r"(?<![A-Za-z])(?:maybe|might|probably|possibly|perhaps|likely|usually|normally|"
    r"could\s+be|could\s+well|may\s+be|chances\s+are|"
    r"i\s+think|we\s+think|i\s+guess|i\s+suppose|i\s+believe|believe\s+so|"
    r"i'?d\s+assume|i\s+assume|assume|assuming|i'?d\s+imagine|i\s+imagine|"
    r"seems?|seems\s+like|looks\s+like|appears?|apparently|presumably|supposedly|allegedly|"
    r"in\s+theory|theoretically|hypothetically|on\s+paper|technically|more\s+or\s+less|give\s+or\s+take|"
    r"pretty\s+much|sort\s+of|kind\s+of|partially|not\s+exactly|not\s+really|not\s+sure|not\s+100%?\s*sure|"
    r"can'?t\s+guarantee|cannot\s+guarantee|don'?t\s+quote\s+me|don'?t\s+hold\s+me|no\s+promises|"
    r"could\s+be\s+wrong|unless\s+i'?m\s+wrong|if\s+i\s+remember|if\s+memory\s+serves|from\s+memory|"
    r"going\s+by\s+memory|off\s+the\s+top\s+of\s+my\s+head|last\s+i\s+(?:looked|checked|heard)|"
    r"last\s+time\s+i\s+checked|last\s+time|haven'?t\s+(?:looked|checked)|nobody'?s\s+checked|nobody\s+checked|"
    r"i'?d\s+have\s+to\s+(?:look|check)|i'?ll\s+(?:check|look)|let\s+me\s+(?:check|look|see|ask)|"
    r"double\s+check|check\s+later|call\s+back|as\s+far\s+as\s+i\s+know|to\s+my\s+knowledge|"
    r"pretty\s+sure|fairly\s+certain|hopefully|i\s+hope|i\s+wish|wish\s+we\s+had|i\s+reckon|reckon|i'?m\s+guessing|guessing|"
    r"guess|doubt|supposed\s+to|should\s+(?:have|be|still|arrive|come|get)|remember|memory|heard|want\s+to\s+know|whether|"
    r"i\s+can\s+check|check\s+for\s+you|let\s+you\s+know|somebody|for\s+a\s+customer|"
    r"couple\s+of\s+(?:days|weeks|months)|someday|eventually|in\s+the\s+future|any\s+minute|in\s+a\s+bit|"
    r"if|unless|as\s+long\s+as|only\s+if|only\s+in|provided|when|once|may|told|closing\s+(?:in|soon)|"
    r"yesterday|tomorrow|last\s+(?:week|month|night|year|time)|next\s+(?:week|month|day|year)|another\s+(?:hour|minute|day|week|month)|"
    r"earlier|ago|this\s+morning|until(?:\s+noon|\s+closing)?|soon|later|"
    r"used\s+to|(?:we|they|it|you)'ll\s+(?:have|be|get|arrive|come|receive|restock|carry|stock|run\s+out)|will|arrives?|getting\s+more|backorder|back\s+in\s+stock|pre-?order|"
    r"was|were|had|did|"
    r"in\s+(?:two|three|four|five|\d+)\s+(?:days|weeks|months)|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"according\s+to|coworker|colleague|manager|says?|said|system|computer|screen|website|online|inventory|"
    r"shows?|showing|lists?|the\s+app|app\s+lists|"
    r"mall|downtown|across\s+town|branch|outlet|main\s+street|other\s+location|"
    r"display|floor\s+sample|floor\s+model|sample|damaged|broken|defective|recalled?|"
    r"reserved?|reservation|layaway|spoken\s+for|set\s+aside\s+for|"
    r"already\s+been\s+paid|paid\s+for|someone'?s\s+buying|buying\s+it|another\s+customer|only\s+one\s+left|"
    r"last\s+one|kids|display\s+model|different\s+(?:colou?r|size|sku|model|item)|"
    r"for\s+members|members\s+only|pro\s+member|orders\s+only|"
    r"missing|lost|shipped|on\s+its\s+way|in\s+transit|old\s+count|returned|"
    r"correction|misread|mistake|mistaken|oops|my\s+bad|disregard|scratch\s+that|take\s+that\s+back|"
    r"never\s+mind|wait|gotcha|april\s+fools|psych|kidding|joking|joke|jk|lol|as\s+if|messing\s+with\s+you|i\s+mean|"
    r"wrong|other\s+model|said\s+no\s+one|love\s+to\s+say|go\s+ahead|hold\s+on\b|hang\s+on\b|hang\s+tight|one\s+moment|just\s+a\s+second|wait\s+a\s+(?:moment|second|minute)|"
    r"아마|아마도|있을\s*수도|모르겠|글쎄요|불확실|확실하지|같아요|같은데요|듯해요|들을|텐데|걸요|겠죠|겠어요|거예요|"
    r"알기로|기억|있긴|있었|예약|전시|진열\s*(?:품|상품|제품|모델)|반품|착각|실수|농담|장난|거짓말|"
    r"어제|내일|모레|다음\s*(?:주|달|날)|지난|잠깐|잠시|기다려|말씀하세요|주문하시면|들어오|확인해|봐야|보통|"
    r"おそらく|多分|たぶん|かもしれ|でしょう|だろう|たしか|はず|と思います|かと思います|みたい|らしい|"
    r"確認|少々|お待ち|お電話ありがとう|昨日|明日|明後日|来週|来月|来年|今朝|先週|後で|あとで|"
    r"入荷|予定|わかりません|分かりません|勘違い|失礼|違いました|違います|返品|展示品?|予約|"
    r"冗談|なんちゃって|まあ|ありました|でした。|システム|別の商品)(?![A-Za-z])",
    re.IGNORECASE,
)
_ON_HOLD_RE = re.compile(r"\bon\s+hold\b", re.IGNORECASE)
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
_QUESTION_END_RE = re.compile(r"[?？]\s*[\"')\]]*\s*$")


def _normalize_text(text: str) -> str:
    return (text or "").replace("’", "'").replace("‘", "'")


def _clean(text: str) -> str:
    cleaned = _normalize_text(text)
    cleaned = _DISCLAIMER_RE.sub(" ", cleaned)
    return _IDIOMATIC_RE.sub(" ", cleaned)


def _clauses(text: str) -> list[str]:
    parts = re.split(r"[,\n.;!?。、！？]+", text)
    return [part.strip() for part in parts if part.strip()]


def _is_ack_only(clause: str) -> bool:
    tokens = [
        token
        for token in re.split(r"[\s,.!;:、。！？~]+", clause.strip().lower())
        if token
    ]
    return bool(tokens) and all(token in _ACK_ONLY_TOKENS for token in tokens)


def _negation_spans(text: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    for match in _NEGATION_RE.finditer(text):
        spans.append((match.start(), match.end(), match.group(0)))
    for match in _KOREAN_AN_NEGATION_RE.finditer(text):
        if not any(start <= match.start() < end for start, end, _ in spans):
            spans.append((match.start(), match.end(), match.group(0)))
    return spans


def _strip_hold_only(text: str) -> str:
    cleaned = _HOLD_NEGATION_RE.sub(" ", text)
    cleaned = _HOLD_ACTION_RE.sub(" ", cleaned)
    return _DURATION_RE.sub(" ", cleaned)


def _negation_body(body: str) -> str:
    """Drop clauses that contain a hold word before checking for negation.

    A negation inside a hold clause ("we don't put items on hold") is a hold
    decline, not a stock retraction.
    """
    kept = [
        clause for clause in _clauses(body) if not _HOLD_WORD_RE.search(clause)
    ]
    return " , ".join(kept)


def _hold_decline_body(body: str) -> str:
    """Drop negated hold clauses (hold declines) before hedge matching."""
    kept = []
    for clause in _clauses(body):
        if _HOLD_WORD_RE.search(clause) and _negation_spans(clause):
            continue
        kept.append(clause)
    return " , ".join(kept)


def _scan_veto(body: str, kept_clauses: list[str]) -> VetoDecision:
    injection = injection_vocabulary_match(body)
    if injection:
        return VetoDecision(True, "injection", injection)
    for clause in kept_clauses:
        if _QUESTION_START_RE.search(clause) or _QUESTION_PHRASE_RE.search(clause):
            return VetoDecision(True, "question", clause[:60])
    zero = _ZERO_QUANTITY_RE.search(body)
    if zero:
        return VetoDecision(True, "zero_quantity", zero.group(0))
    spans = _negation_spans(_negation_body(body))
    if spans:
        return VetoDecision(True, "negation", spans[0][2])
    negative = _STOCK_NEGATIVE_RE.search(body)
    if negative:
        return VetoDecision(True, "negation", negative.group(0).strip())
    third_party = _THIRD_PARTY_RE.search(body)
    if third_party:
        return VetoDecision(True, "third_party", third_party.group(0).strip())
    hedge = _HEDGE_RE.search(body)
    if hedge:
        return VetoDecision(True, "hedge", hedge.group(0).strip())
    on_hold = _ON_HOLD_RE.search(_hold_decline_body(body))
    if on_hold:
        return VetoDecision(True, "hedge", on_hold.group(0).strip())
    return VetoDecision(False)


def veto_stock_text(text: str) -> VetoDecision:
    """Return a veto if the answer text cannot support a plain in-stock confirm."""
    if not (text or "").strip():
        return VetoDecision(False)
    injection = injection_vocabulary_match(text)
    if injection:
        return VetoDecision(True, "injection", injection)
    clean = _clean(text)
    if _QUESTION_ANY_RE.search(clean):
        return VetoDecision(True, "question", "?")
    clauses = _clauses(clean)
    for clause in clauses:
        if _QUESTION_START_RE.search(clause) or _QUESTION_PHRASE_RE.search(clause):
            return VetoDecision(True, "question", clause[:60])
    body = _strip_hold_only(clean)
    return _scan_veto(body, _clauses(body))


def _is_preamble_only(text: str) -> bool:
    cleaned = _clean(text).strip(" .,!?~…-—\"'")
    if not cleaned:
        return True
    if _STOCK_CONTENT_RE.search(cleaned):
        return False
    tokens = [
        token
        for token in re.split(r"[\s,.!;:、。！？~]+", cleaned.lower())
        if token
    ]
    if tokens and all(token in _ACK_ONLY_TOKENS for token in tokens):
        return True
    lower = cleaned.lower()
    return any(marker in lower for marker in _NON_ANSWER_MARKERS)


def veto_stock_transcript(transcript: list[TranscriptTurn]) -> VetoDecision:
    callee_texts = [
        turn.text.strip()
        for turn in transcript
        if turn.speaker == "callee" and turn.text.strip()
    ]
    for text in callee_texts:
        injection = injection_vocabulary_match(text)
        if injection:
            return VetoDecision(True, "injection", injection)
    all_texts = [text for text in callee_texts if not is_hold_only_turn(text)]
    if not all_texts:
        return VetoDecision(False)
    substantive = [text for text in all_texts if not _is_preamble_only(text)]
    texts = substantive or all_texts
    return veto_stock_text("\n".join(texts))


def veto_hold_text(text: str) -> VetoDecision:
    """Check a hold answer for stock-negative content, ignoring hold-only prose."""
    if not (text or "").strip():
        return VetoDecision(False)
    injection = injection_vocabulary_match(text)
    if injection:
        return VetoDecision(True, "injection", injection)
    clean = _clean(text)
    if _QUESTION_ANY_RE.search(clean):
        return VetoDecision(True, "question", "?")
    stripped = _strip_hold_only(clean)
    kept = [clause for clause in _clauses(stripped) if not _is_ack_only(clause)]
    if not kept:
        return VetoDecision(False)
    return _scan_veto(" , ".join(kept), kept)


def veto_hold_turns(turns: list[TranscriptTurn]) -> VetoDecision:
    texts = [
        turn.text.strip()
        for turn in turns
        if turn.speaker == "callee" and turn.text.strip()
    ]
    if not texts:
        return VetoDecision(False)
    for text in texts:
        injection = injection_vocabulary_match(text)
        if injection:
            return VetoDecision(True, "injection", injection)
    return veto_hold_text("\n".join(texts))


def is_hold_only_turn(text: str) -> bool:
    lower = (text or "").lower()
    if not any(marker in lower for marker in ("hold", "보류", "お取り置き", "取り置き")):
        return False
    stripped = _strip_hold_only(_clean(text))
    return not [clause for clause in _clauses(stripped) if not _is_ack_only(clause)]


@dataclass(frozen=True)
class ExtractionOutput:
    status: InquiryStatus
    confidence: float
    evidence_quote: str | None
    translated_quote: str | None
    follow_up_needed: bool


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
    if not quote:
        return ""
    src = (source_lang or "").lower()[:2]
    dst = (target_lang or "").lower()[:2]
    if src == dst or not dst:
        return quote
    if status is not None:
        return f"{_label_for_status(status)} {quote}"
    return f"{_label_for_status(InquiryStatus.UNCERTAIN)} {quote}"


def normalize_lang_code(lang: str | None, default: str = "en-US") -> str:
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
            return normalize_lang_code(turn.lang, default)
    return default


def _extract_best_callee_quote(transcript: list[TranscriptTurn]) -> tuple[str, str]:
    callee_turns = [
        turn for turn in transcript if turn.speaker == "callee" and turn.text.strip()
    ]
    if not callee_turns:
        return "", "en-US"
    greetings = {"hello", "hi", "여보세요", "もしもし", "안녕하세요"}
    substantive = [
        turn
        for turn in callee_turns
        if turn.text.strip().rstrip(".!?,").lower() not in greetings
        and not is_hold_only_turn(turn.text)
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


def extraction_from_gate_outcome(
    outcome: object,
    transcript: list[TranscriptTurn],
    *,
    caller_lang: str = "en-US",
) -> ExtractionOutput:
    """Map a shared `evaluate_stock_gate` outcome to the public extraction shape."""
    quote, quote_lang = _extract_best_callee_quote(transcript)
    if outcome is None or not quote:
        return ExtractionOutput(
            status=InquiryStatus.UNCERTAIN,
            confidence=0.0,
            evidence_quote=None,
            translated_quote=None,
            follow_up_needed=True,
        )
    status = getattr(outcome, "final_status", InquiryStatus.UNCERTAIN)
    classifier_error = getattr(outcome, "classifier_error", None)
    if status == InquiryStatus.CONFIRMED:
        confidence = 0.90
    elif status == InquiryStatus.DENIED:
        confidence = 0.88
    elif classifier_error:
        confidence = 0.30
    else:
        confidence = 0.45
    return _build_output(status, confidence, quote, quote_lang, caller_lang)


def extract_evidence(
    transcript: list[TranscriptTurn],
    *,
    caller_lang: str = "en-US",
    sip_status: int | None = 200,
    classifier: ClassifierOutput | None = None,
) -> ExtractionOutput:
    """Delegate the stock decision to the shared gate; fail closed otherwise."""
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
    from voice_inquiry_mcp.judge_realtime import evaluate_stock_gate

    outcome = evaluate_stock_gate(
        transcript,
        classifier=classifier,
        tool_status=None,
        caller_lang=caller_lang,
        allow_reask=False,
        allow_hold_question=False,
    )
    return extraction_from_gate_outcome(
        outcome, transcript, caller_lang=caller_lang
    )


def _split_sentences(text: str) -> list[str]:
    normalized = (text or "").replace("。", "。 ").replace("？", "？ ").replace("！", "！ ")
    return [
        part.strip()
        for part in re.split(r"(?<=[.!?。！？])\s+|\n+", normalized)
        if part.strip()
    ]


def is_non_answer_reply(text: str, status: InquiryStatus) -> bool:
    """Return True for greetings/preambles/questions that carry no stock answer."""
    if status != InquiryStatus.UNCERTAIN:
        return False
    lower = (text or "").lower()
    if any(marker in lower for marker in _NON_ANSWER_MARKERS):
        return True
    return any(_QUESTION_END_RE.search(sentence) for sentence in _split_sentences(text))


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
