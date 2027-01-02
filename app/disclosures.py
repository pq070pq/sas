"""Plain answers about a US company, each tied to a sentence and a link in its SEC filings.

Nothing is inferred from a form number alone when the answer needs the text, conditional
sentences are not treated as events, and a missing answer is reported as missing.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone

from . import sec_filings

logger = logging.getLogger(__name__)

MAX_DOCUMENTS = 14
READ_DAYS = 550
TIME_BUDGET = 32
_CACHE_TTL = 1800
_results: dict[str, tuple[float, dict]] = {}
_documents: dict[str, list[dict]] = {}
_running: dict[str, asyncio.Task] = {}

_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december")
_AR_MONTHS = ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس",
              "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")
_DATE = re.compile(r"\b(" + "|".join(_MONTHS) + r")\s+(\d{1,2}),?\s+(20\d\d)\b", re.I)
_SPLIT = re.compile(r"reverse\s+(?:stock\s+|share\s+)?split|share\s+(?:consolidation|combination)|consolidation\s+of\s+(?:its|our|the)\s+[\w\s]{0,30}shares", re.I)
_RATIO = re.compile(r"\b1[\s-]*(?:for|:)[\s-]*(\d{1,4})\b|\b(\d{1,4})[\s-]*(?:for|:|to)[\s-]*(?:1|one)\b", re.I)
_RANGE = re.compile(r"\brang(?:e|ing)\b|\bbetween\b|\bnot\s+(?:less|more)\s+than\b|\bup\s+to\b|\bat\s+least\b|\bany\s+whole\s+number\b", re.I)
_EFFECT = re.compile(r"took\s+effect|take\s+effect|bec[ao]me\s+effective|effective(?:ness)?\s+(?:as\s+of|on|at|date|time)|(?:was|is|be|been)\s+effective|\beffected\b|\bimplemented\b|split-adjusted", re.I)
_REGAINED = re.compile(r"\b(?:regained|achieved|back\s+in|returned\s+to|demonstrated)\s+compliance|(?:is|was)\s+(?:now|again|once\s+again)\s+in\s+compliance\s+with", re.I)
_DEFICIENT = re.compile(r"\breceived\b.{0,160}?\b(?:deficiency|notice|notification|letter)\b", re.I)
_DEFICIENT_WHY = re.compile(r"deficien|not\s+in\s+compliance|no\s+longer\s+(?:meet|in\s+compliance|compl)|non-?compliance|fail(?:ed|ure)\s+to|\bbelow\b|does\s+not\s+(?:meet|comply)|did\s+not\s+(?:meet|comply)", re.I)
_DELIST = re.compile(r"determined\s+to\s+(?:delist|commence\s+.{0,40}delist)|delist(?:ing)?\s+determination|(?:staff|panel|nasdaq|nyse|exchange)\b.{0,80}\b(?:determined|decided|notified).{0,120}\bwill\s+be\s+(?:suspended|delisted)", re.I)
_ATM_END = re.compile(r"(?:\bATM\b|at[\s-]the[\s-]market|sales\s+agreement).{0,160}\bterminated\b|\bterminated\b.{0,120}(?:\bATM\b|at[\s-]the[\s-]market)", re.I)
_OFFER = re.compile(r"\b(?:we\s+are|the\s+company\s+is|selling\s+(?:stock|share)holders?\s+(?:are|may))\s+(?:hereby\s+)?offer", re.I)
_PLANNED = re.compile(r"\b(?:will|expect(?:s|ed)?|anticipat(?:es|ed)|intend(?:s|ed)?|plan(?:s|ned)?|scheduled)\b", re.I)
_DEADLINE = re.compile(r"\b(?:before|prior\s+to|no\s+later\s+than|by)\b", re.I)
_EQUITY = re.compile(r"\bcommon\s+(?:stock|shares)\b|\bordinary\s+shares\b|american\s+depositary|pre-?funded\s+warrants", re.I)
_DEBT = re.compile(r"\b(?:senior\s+|subordinated\s+|convertible\s+)?notes\b|\bdebentures\b|\bbonds\b", re.I)
# A condition before the phrase means it has not happened.
_CONDITION = re.compile(r"\b(?:if|unless|until|whether|(?-i:may)|might|could|would|should|cannot|can|no\s+assurance|no\s+guarantee|in\s+order\s+to|failure\s+to|not\s+received|have\s+not|has\s+not|had\s+not|upon\s+which|in\s+the\s+event)\b", re.I)
_LISTING = re.compile(r"nasdaq|nyse|listing|exchange|minimum\s+bid", re.I)
_RULES = (
    ("bid", "الحد الأدنى للسعر (1 دولار)", re.compile(r"minimum\s+(?:closing\s+)?bid|bid\s+price|5550\(a\)\(2\)|5450\(a\)\(1\)|\$1\.00", re.I)),
    ("equity", "حقوق الملكية أو القيمة السوقية", re.compile(r"(?:stock|share)holders.{0,3}\s+equity|market\s+value\s+of|5550\(b\)|5450\(b\)", re.I)),
    ("reports", "التأخر في التقارير المالية", re.compile(r"5250\(c\)|timely\s+fil|periodic\s+(?:financial\s+)?report", re.I)),
)
_PROSPECTUS = {"424B1", "424B2", "424B3", "424B4", "424B5", "424B7"}
_REGISTRATION = {"S-1", "S-3", "F-1", "F-3", "S-3ASR", "F-3ASR"}
_PERIODIC = {"10-Q", "10-K", "20-F", "40-F"}
_EXTRA_LABELS = {
    "3": "ملكية مطّلع جديد", "4": "صفقة مطّلع", "5": "تقرير سنوي لصفقات المطّلعين", "144": "نية بيع أسهم من مطّلع",
    "EFFECT": "نفاذ تسجيل الأوراق المالية", "DEF 14A": "دعوة اجتماع المساهمين", "PRE 14A": "دعوة مبدئية لاجتماع المساهمين",
    "POS AM": "تحديث تسجيل الطرح", "S-8": "تسجيل أسهم للموظفين", "D": "طرح خاص بدون تسجيل", "15-12G": "إلغاء تسجيل الأسهم",
    "FWP": "مواد تسويق طرح", "RW": "سحب طلب تسجيل", "13F-HR": "حيازات مؤسسة استثمارية", "S-3ASR": "تسجيل طرح أوراق مالية",
    "F-3ASR": "تسجيل طرح أوراق مالية", "S-4": "تسجيل أسهم لصفقة اندماج", "F-4": "تسجيل أسهم لصفقة اندماج",
}


def arabic_date(value) -> str:
    try:
        day = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    except ValueError:
        return "غير متوفر"
    return f"{day.day} {_AR_MONTHS[day.month - 1]} {day.year}"


def _dates(text: str) -> list[tuple[int, date]]:
    found = []
    for match in _DATE.finditer(text):
        try:
            found.append((match.start(), date(int(match[3]), _MONTHS.index(match[1].lower()) + 1, int(match[2]))))
        except ValueError:
            continue
    return found


def document_sentences(raw: str) -> list[str]:
    text = re.sub(r"(?is)<(script|style|ix:header|head)\b.*?</\1>", " ", raw[:4_000_000])
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"(?i)</(?:p|div|tr|li|h\d|table)>|<br\s*/?>", "\n", text)
    text = html.unescape(re.sub(r"<[^>]{0,4000}>", "", text)).replace("\xa0", " ").replace("’", "'")
    sentences = []
    for block in text.split("\n"):
        block = re.sub(r"\s+", " ", block).strip()
        if len(block) > 24:
            sentences += [part for part in re.split(r"(?<=[a-z0-9)”\"%]\.)(?<!p\.m\.)(?<!a\.m\.)(?<!Inc\.)(?<!Corp\.)(?<!Ltd\.)(?<!Co\.)(?<!No\.)\s+(?=[A-Z“\"(])", block) if len(part) > 24]
    return sentences


def _happened(sentence: str, match) -> bool:
    return not _CONDITION.search(sentence[max(0, match.start() - 170):match.end()])


def _ratio(match) -> int | None:
    value = int(match[1] or match[2])
    return value if value > 1 else None


def _split_events(sentences: list[str], index: int) -> list[dict]:
    sentence = sentences[index]
    effect = _EFFECT.search(sentence)
    if not effect or not _happened(sentence, effect):
        return []
    dates = _dates(sentence)
    if not dates or _DEADLINE.search(sentence[effect.start():effect.end() + 25]):
        return []
    planned = bool(_PLANNED.search(sentence[max(0, effect.start() - 60):effect.start()]))
    ratios = [(m.start(), _ratio(m)) for m in _RATIO.finditer(sentence) if _ratio(m)]
    distinct = list(dict.fromkeys(value for _, value in ratios))
    if len(distinct) > 1:
        if _RANGE.search(sentence):
            return []
        events = []
        for at, value in ratios:
            following = next((day for position, day in dates if position > at), None)
            if following:
                events.append({"day": following, "ratio": value, "planned": planned})
        return events
    after = [day for position, day in dates if position > effect.start()]
    day = after[0] if after else dates[-1][1]
    ratio = distinct[0] if distinct else None
    if ratio is None:
        # The ratio may sit just before; use the closest sentence, and only if it names a single one.
        for text in reversed(sentences[max(0, index - 3):index]):
            near = {_ratio(m) for m in _RATIO.finditer(text)} - {None} if _SPLIT.search(text) else set()
            if near:
                ratio = near.pop() if len(near) == 1 and not _RANGE.search(text) else None
                break
    return [{"day": day, "ratio": ratio, "planned": planned}]


def extract_events(raw: str) -> list[dict]:
    """Dated facts stated in one document, each with its own sentence."""
    sentences, events = document_sentences(raw), []

    def add(topic, kind, sentence, day=None, **extra):
        events.append({"topic": topic, "kind": kind, "day": day.isoformat() if day else None,
                       "quote": sentence[:420] + ("…" if len(sentence) > 420 else ""), **extra})

    opening = " ".join(sentences[:60])
    shares, debt = len(_EQUITY.findall(opening)), len(_DEBT.findall(opening))
    if shares or debt:
        events.append({"topic": "security", "kind": "equity" if shares >= debt else "debt", "day": None, "quote": None})

    for index, sentence in enumerate(sentences):
        days = _dates(sentence)
        if _SPLIT.search(sentence):
            for event in _split_events(sentences, index):
                add("split", "effective", sentence, event["day"], ratio=event["ratio"], planned=event["planned"])
        nearby = sentence + " " + (sentences[index + 1] if index + 1 < len(sentences) else "")
        regained = _REGAINED.search(sentence)
        if regained and _LISTING.search(nearby) and _happened(sentence, regained):
            rule = next((key for key, _, pattern in _RULES if pattern.search(sentence)), None)
            before = [day for position, day in days if position < regained.start()]
            add("compliance", "regained", sentence, before[-1] if before else None, rule=rule)
        elif not regained:
            notice = _DEFICIENT.search(sentence)
            if notice and _LISTING.search(nearby) and _DEFICIENT_WHY.search(nearby) and _happened(sentence, notice) and not _REGAINED.search(nearby):
                rule = next((key for key, _, pattern in _RULES if pattern.search(nearby)), None)
                add("compliance", "deficient", sentence, days[0][1] if days else None, rule=rule)
        delist = _DELIST.search(sentence)
        if delist and _happened(sentence, delist):
            before = [day for position, day in days if position < delist.end()]
            add("delisting", "determined", sentence, before[0] if before else None)
        ended = _ATM_END.search(sentence)
        if ended and _happened(sentence, ended):
            add("atm", "ended", sentence, days[-1][1] if days else None)
        offer = _OFFER.search(sentence)
        if offer and not any(event["topic"] == "offer" for event in events):
            add("offer", "stated", sentence)
    return events


def _base(filing) -> str:
    return filing["form"].removesuffix("/A")


def filing_row(filing) -> dict:
    form, described = filing["form"], sec_filings.describe_filing(filing)
    base = _base(filing)
    label = described["label"] if described else _EXTRA_LABELS.get(base, "ملف آخر")
    if not described and form.endswith("/A"):
        label += " (تعديل)"
    group = ("offering" if base in _PROSPECTUS | _REGISTRATION | {"EFFECT", "POS AM", "D", "FWP", "RW", "S-4", "F-4"}
             else "financial" if base in _PERIODIC | {"NT 10-Q", "NT 10-K"}
             else "ownership" if base in {"3", "4", "5", "144"} or "13D" in base or "13G" in base
             else "events" if base in {"8-K", "6-K", "25", "25-NSE", "15-12G"} else "other")
    return {"form": form, "filed": filing["filed"], "date": arabic_date(filing["filed"]), "label": label, "group": group, "url": filing["url"]}


def choose_documents(filings, today: date) -> list[dict]:
    """The few filings most likely to state the answers, newest first in each group."""
    oldest = (today - timedelta(days=READ_DAYS)).isoformat()
    recent = [row for row in filings if row["filed"] >= oldest and row["url"] and not row["url"].endswith("/")]

    def take(count, keep):
        return [row for row in recent if keep(row)][:count]

    wanted = (
        take(4, lambda row: _base(row) == "8-K" and {"3.01", "3.03", "5.03"} & set(row["items"]))
        + take(2, lambda row: _base(row) in _PROSPECTUS)
        + take(5, lambda row: _base(row) == "6-K")
        + take(1, lambda row: _base(row) in _PERIODIC)
        + take(3, lambda row: _base(row) == "8-K" and {"7.01", "8.01"} & set(row["items"]))
        + take(1, lambda row: _base(row) in _REGISTRATION)
    )
    return list({row["url"]: row for row in wanted}.values())[:MAX_DOCUMENTS]


async def _read(filing) -> list[dict] | None:
    url = filing["url"]
    if url in _documents:
        return _documents[url]
    raw = await sec_filings._get_text(url)
    if raw is None:
        return None
    events = await asyncio.to_thread(extract_events, raw)
    if _base(filing) == "6-K" and not any(event["topic"] != "security" for event in events):
        # The report itself is usually a cover page; the announcement is its first exhibit.
        folder = url.rpartition("/")[0]
        listing = await sec_filings._get_json(folder + "/index.json")
        names = [str(item.get("name") or "") for item in (((listing or {}).get("directory") or {}).get("item") or []) if isinstance(item, dict)]
        exhibit = next((name for name in sorted(names) if re.fullmatch(r"[\w.-]*ex[-_]?99[\w.-]*\.html?", name, re.I)), None)
        text = await sec_filings._get_text(f"{folder}/{exhibit}") if exhibit else None
        if listing is None or (exhibit and text is None):
            return None
        if text:
            events = [{**event, "url": f"{folder}/{exhibit}"} for event in await asyncio.to_thread(extract_events, text)]
    _documents[url] = events
    while len(_documents) > 800:
        _documents.pop(next(iter(_documents)))
    return events


def _evidence(event) -> dict:
    return {"quote": event.get("quote"), "url": event.get("url"), "form": event.get("form"), "filed": event.get("filed"),
            "filed_text": arabic_date(event.get("filed"))}


def _answer(key, question, answer, tone="neutral", detail="", event=None, *, meaning="", advice="", risk=0, reason="") -> dict:
    """``risk`` feeds the overall reading: 1 a note, 2 caution, 3 serious on its own."""
    return {"key": key, "question": question, "answer": answer, "tone": tone, "detail": detail,
            "meaning": meaning, "advice": advice, "risk": risk, "reason": reason,
            "evidence": _evidence(event) if event else None}


def overall_reading(answers, complete: bool) -> dict:
    """One caution level from the stated facts. It never says to buy or sell."""
    flagged = sorted((item for item in answers if item["risk"] >= 2), key=lambda item: -item["risk"])
    score = sum(item["risk"] for item in flagged)
    reasons = [item["reason"] for item in flagged if item["reason"]]
    advice = list(dict.fromkeys(item["advice"] for item in flagged if item["advice"]))[:3]
    if score >= 4 or any(item["risk"] >= 3 for item in flagged):
        level, title = "high", "مخاطر مرتفعة"
        summary = "ظهرت في ملفات الشركة أمور تؤثر مباشرة على حملة السهم."
        advice.insert(0, "التوصية: حذر شديد. لا تعتمد على حركة السعر وحدها، وراجع النقاط التالية قبل أي قرار.")
    elif flagged:
        level, title = "caution", "انتبه"
        summary = "ظهر في ملفات الشركة أمر يستحق المراجعة."
        advice.insert(0, "التوصية: راجع هذه النقطة قبل أي قرار.")
    elif not complete:
        level, title, summary = "unknown", "القراءة غير مكتملة", "تعذرت قراءة بعض الملفات، فلا نقدر نعطيك خلاصة موثوقة الآن."
        advice = ["التوصية: أعد البحث بعد قليل، أو افتح الملفات الرسمية."]
    else:
        level, title = "clear", "لم تظهر مخاطر واضحة"
        summary = "ما ظهر في الملفات المقروءة تقسيم قريب أو طرح أسهم حديث أو مخالفة إدراج قائمة أو شطب."
        advice = ["التوصية: هذا لا يعني أن السهم فرصة. الإفصاحات وحدها لا تكفي؛ راجع التحليل والسيولة والأخبار."]
    if flagged and not complete:
        summary += " وبعض الملفات لم تُقرأ، فقد توجد أمور أخرى."
    return {"level": level, "title": title, "summary": summary, "reasons": reasons, "advice": advice}


def _split_answer(events, today, missing):
    question, rows = "هل فيه تقسيم عكسي؟", []
    for event in sorted((e for e in events if e["topic"] == "split"), key=lambda e: (e["day"], e["planned"], not e["ratio"])):
        # The legal date and the first trading date are days apart but describe one split.
        same = next((row for row in rows if (date.fromisoformat(event["day"]) - date.fromisoformat(row["day"])).days <= 6
                     and (not row["ratio"] or not event["ratio"] or row["ratio"] == event["ratio"])), None)
        if same is None:
            rows.append(dict(event))
        else:
            if event["ratio"] and not same["ratio"]:
                same.update(ratio=event["ratio"], quote=event["quote"], url=event["url"], form=event["form"], filed=event["filed"])
            same["planned"] = same["planned"] and event["planned"]
    if not rows:
        return _answer("split", question, "لم يظهر", detail=missing)

    def describe(row):
        ratio = "النسبة غير واضحة" if not row["ratio"] else f"1 مقابل {row['ratio']}"
        return f"{arabic_date(row['day'])} ({ratio})"

    rows.sort(key=lambda row: row["day"], reverse=True)
    coming = [row for row in rows if row["day"] > today.isoformat()]
    done = [row for row in rows if row["day"] <= today.isoformat()]
    history = f"ظهر في الملفات {len(done)} تقسيمات. قبله: " + "، ".join(describe(row) for row in done[1:4]) + "." if len(done) > 2 else f"قبله: {describe(done[1])}." if len(done) == 2 else ""
    if coming:
        return _answer("split", question, "نعم، قادم في " + describe(coming[-1]), "bad", history, coming[-1], meaning="التقسيم العكسي يجمع عدة أسهم في سهم واحد، فيرتفع السعر حسابيًا وينقص عدد أسهمك. قيمة ما تملكه لا تزيد بسببه.",
                       advice="تأكد من تاريخ التقسيم ونسبته؛ عدد أسهمك وسعرها سيتغيران يومها.", risk=2, reason="تقسيم عكسي قادم")
    if done[0]["planned"]:
        history = ("هذا الموعد معلن مسبقًا، وما ظهر في الملفات المقروءة تأكيد التنفيذ. " + history).strip()
    many = sum(date.fromisoformat(row["day"]) >= today - timedelta(days=365) for row in done)
    fresh = many > 0
    return _answer("split", question, ("كان مقررًا في " if done[0]["planned"] else "لا يوجد قادم. آخر تقسيم: ") + describe(done[0]), "warn" if fresh else "neutral", history, done[0], meaning="التقسيم العكسي يجمع عدة أسهم في سهم واحد، فيرتفع السعر حسابيًا وينقص عدد أسهمك. قيمة ما تملكه لا تزيد بسببه.",
                   advice="تكرار التقسيم العكسي يعني غالبًا أن السعر كان يهبط كل مرة؛ قارن السعر بعد كل تقسيم." if many >= 2 else "",
                   risk=2 if many >= 2 else 1 if fresh else 0, reason=f"تقسيم عكسي متكرر: {many} مرات خلال سنة" if many > 2 else "تقسيمان عكسيان خلال سنة" if many == 2 else "")


def _compliance_answer(events, today, missing):
    question, labels = "هل الشركة ملتزمة بشروط الإدراج؟", {key: label for key, label, _ in _RULES}
    rows = [event for event in events if event["topic"] == "compliance"]
    # An undated sentence only repeats an event that the same filing already dates.
    dated = {(row["source"], row["kind"], row["rule"]) for row in rows if row["day"]}
    rows = [row for row in rows if row["day"] or (row["source"], row["kind"], row["rule"]) not in dated]
    if not rows:
        return _answer("compliance", question, "لم تظهر مخالفة", detail=missing)

    def newest(kind, rule):
        chosen = [row for row in rows if row["kind"] == kind and row["rule"] == rule]
        return max(chosen, key=lambda row: (row["day"] or row["filed"], row["filed"]), default=None)

    # Cure periods end within a year; an older notice without a follow-up says nothing about today.
    limit = (today - timedelta(days=400)).isoformat()
    still_open, closed, unclear, old = [], [], [], []
    for rule in {row["rule"] for row in rows}:
        bad, good = newest("deficient", rule), newest("regained", rule)
        if good and (not bad or (good["day"] or good["filed"]) >= (bad["day"] or bad["filed"])):
            closed.append((rule, good))
        elif (bad["day"] or bad["filed"]) < limit:
            old.append((rule, bad))
        elif rule is None or (not good and newest("regained", None) and (newest("regained", None)["day"] or newest("regained", None)["filed"]) >= (bad["day"] or bad["filed"])):
            unclear.append((rule, bad))
        else:
            still_open.append((rule, bad))
    when = lambda row: arabic_date(row["day"]) if row["day"] else "حسب ملف " + arabic_date(row["filed"])
    latest = lambda pairs: max(pairs, key=lambda pair: pair[1]["day"] or pair[1]["filed"])
    if still_open:
        rule, row = latest(still_open)
        return _answer("compliance", question, f"إشعار مخالفة: {labels.get(rule, 'شرط إدراج')} — {when(row)}", "bad",
                       "ما ظهر في الملفات المقروءة أن الشركة عالجت هذه المخالفة.", row,
                       meaning="البورصة نبهت الشركة أنها خالفت شرطًا للبقاء مدرجة. غالبًا تعطيها مهلة، وإذا ما عالجت الوضع قد يبدأ إجراء الشطب.",
                       advice="افتح إشعار المخالفة وشف موعد نهاية المهلة وخطة الشركة.", risk=2, reason="مخالفة إدراج قائمة: " + labels.get(rule, "شرط إدراج"))
    if unclear:
        _, row = latest(unclear)
        return _answer("compliance", question, f"إشعار من البورصة في {when(row)}، ووضعه الحالي غير واضح", "warn", "افتح الملف للتأكد.", row,
                       meaning="وصل للشركة إشعار من البورصة، والنص لا يوضح هل انتهى الموضوع.",
                       advice="افتح إشعار البورصة وتأكد هل عولج.", risk=2, reason="إشعار من البورصة وضعه غير واضح")
    if old and not closed:
        _, row = latest(old)
        return _answer("compliance", question, f"إشعار قديم — {when(row)}، ولم يظهر إشعار أحدث", "neutral", missing, row,
                       meaning="مضى على الإشعار أكثر من سنة، فلا يدل وحده على وضع الشركة اليوم.")
    rule, row = latest(closed)
    return _answer("compliance", question, f"نعم، استعادت الالتزام — {when(row)}", "good",
                   f"الشرط: {labels[rule]}." if rule else "", row,
                   meaning="كانت فيه مخالفة سابقة وأُغلقت. الالتزام اليوم لا يضمن استمراره إذا هبط السعر مرة ثانية.")


def build_answers(filings, events, today: date, read: int, complete: bool) -> list[dict]:
    missing = f"بحثنا في {read} ملف حديث." if complete else f"قرأنا {read} ملف فقط وتعذر الباقي؛ أعد المحاولة لاحقًا."
    since = lambda days: (today - timedelta(days=days)).isoformat()

    def latest(days, keep):
        return next((row for row in filings if row["filed"] >= since(days) and keep(row)), None)

    answers = [_split_answer(events, today, missing)]

    prospectus = latest(365, lambda row: _base(row) in _PROSPECTUS)
    ended = max((e for e in events if e["topic"] == "atm"), key=lambda e: e["day"] or e["filed"], default=None)
    note = f"برنامج البيع التدريجي في السوق (ATM) أُنهي في {arabic_date(ended['day'])}." if ended and ended["day"] and ended["day"] <= today.isoformat() else ""
    question = "هل فيه طرح أسهم أو أوراق مالية؟"
    if prospectus:
        recent = prospectus["filed"] >= since(60)
        mine = [e for e in events if e["source"] == prospectus["url"]]
        stated = next((e for e in mine if e["topic"] == "offer"), None)
        kind = next((e["kind"] for e in mine if e["topic"] == "security"), None)
        label = {"equity": "نشرة طرح أسهم", "debt": "نشرة طرح سندات أو ديون"}.get(kind, "نشرة طرح لم يتضح نوعها")
        answers.append(_answer(
            "offering", question, f"{label} — {arabic_date(prospectus['filed'])}",
            "neutral" if kind == "debt" else "bad" if recent and kind == "equity" else "warn", note, stated or prospectus,
            meaning={"equity": "الشركة أو مساهمون فيها يبيعون أسهمًا. إذا كانت أسهمًا جديدة يزيد العدد وتقل حصة كل سهم، وقد يضغط ذلك على السعر.",
                     "debt": "الشركة تقترض من المستثمرين. هذا لا يزيد عدد الأسهم مباشرة، إلا إذا كانت السندات قابلة للتحويل."}.get(kind, "نوع النموذج يدل على طرح، لكن النص لم يوضح هل هو أسهم أم ديون."),
            advice="افتح نشرة الطرح وشف سعر الطرح وعدد الأسهم وحقوق الشراء المرفقة (Warrants)، وقارن سعر الطرح بالسعر الحالي." if recent and kind != "debt" else "",
            risk=2 if recent and kind == "equity" else 1 if recent and kind is None else 0, reason="طرح أسهم حديث" if kind == "equity" else ""))
    else:
        answers.append(_answer("offering", question, "لا توجد نشرة طرح خلال سنة", "good", note))

    registration = latest(1095, lambda row: _base(row) in _REGISTRATION)
    if registration:
        effect = latest(1095, lambda row: row["form"] == "EFFECT" and row["filed"] >= registration["filed"])
        answers.append(_answer("registration", "هل سجّلت الشركة أوراقًا للبيع مستقبلًا؟", f"نعم، نموذج \u2066{registration['form']}\u2069 — {arabic_date(registration['filed'])}", "warn",
                               f"ظهر إشعار نفاذ في {arabic_date(effect['filed'])}." if effect else "ما ظهر إشعار نفاذ بعد هذا التسجيل.", registration,
                               meaning="التسجيل يسمح للشركة ببيع أوراق لاحقًا عند نفاذه. وجوده لا يعني أن البيع حصل.", risk=1))
    else:
        answers.append(_answer("registration", "هل سجّلت الشركة أوراقًا للبيع مستقبلًا؟", "لا يوجد تسجيل خلال 3 سنوات", "good"))

    compliance = _compliance_answer(events, today, missing)
    answers.append(compliance)

    removal = latest(365, lambda row: _base(row) in {"25", "25-NSE"})
    decided = max((e for e in events if e["topic"] == "delisting"), key=lambda e: e["day"] or e["filed"], default=None)
    solved = [e for e in events if e["topic"] == "compliance" and e["kind"] == "regained"]
    if removal:
        answers.append(_answer("delisting", "هل فيه قرار شطب؟", f"إشعار إلغاء إدراج — {arabic_date(removal['filed'])}", "bad",
                               "قد يخص نوعًا واحدًا من أوراق الشركة؛ افتح الملف للتأكد.", removal,
                               meaning="هذا النموذج يبدأ إلغاء إدراج ورقة مالية من البورصة. قد يكون السهم نفسه، أو سندات أو حقوق شراء (Warrants) فقط.",
                               advice="افتح نموذج الإلغاء وتأكد أي ورقة يقصد.", risk=3, reason="إشعار إلغاء إدراج"))
    elif decided and not any((e["day"] or e["filed"]) >= (decided["day"] or decided["filed"]) for e in solved):
        answers.append(_answer("delisting", "هل فيه قرار شطب؟", f"البورصة قررت الشطب — {arabic_date(decided['day'] or decided['filed'])}", "bad",
                               "قد تكون الشركة طلبت استئنافًا؛ راجع الملف.", decided,
                               meaning="إذا نُفذ الشطب ينتقل السهم غالبًا إلى السوق الثانوي (OTC)، وتقل سيولته ويصعب بيعه.",
                               advice="تأكد هل طلبت الشركة جلسة استئناف وموعدها.", risk=3, reason="البورصة قررت الشطب"))
    else:
        answers.append(_answer("delisting", "هل فيه قرار شطب؟", "لم يظهر", "good" if complete else "neutral", missing))

    def has(items):
        return lambda row: _base(row) == "8-K" and set(items) & set(row["items"])

    alarm = latest(365, has({"1.03", "4.02"})) or latest(180, lambda row: _base(row) in {"NT 10-Q", "NT 10-K"})
    answers.append(_answer("alarm", "هل فيه إفلاس أو تأخر أو خطأ في القوائم المالية؟", f"{filing_row(alarm)['label']} — {arabic_date(alarm['filed'])}", "bad", "", alarm,
                           meaning="تأخر التقرير يعني أن الأرقام الحديثة غير متاحة بعد، وقد يؤدي لمخالفة إدراج." if _base(alarm).startswith("NT")
                           else "هذا من أخطر الإفصاحات؛ قد يمس حقوق المساهمين أو صحة الأرقام المعلنة سابقًا.",
                           advice="اقرأ سبب التأخر في النموذج." if _base(alarm).startswith("NT") else "اقرأ الملف كاملًا قبل أي قرار.",
                           risk=2 if _base(alarm).startswith("NT") else 3, reason=filing_row(alarm)["label"])
                   if alarm else _answer("alarm", "هل فيه إفلاس أو تأخر أو خطأ في القوائم المالية؟", "لا يوجد نموذج بذلك خلال المدة الأخيرة", "good",
                                         "الشركات الأجنبية لا تستخدم كل هذه النماذج." if any(_base(r) == "6-K" for r in filings[:40]) else ""))

    change = latest(365, has({"5.02", "4.01"}))
    if change:
        answers.append(_answer("management", "هل تغيّرت الإدارة أو المراجع؟", f"{filing_row(change)['label']} — {arabic_date(change['filed'])}", "warn", "", change,
                               meaning="قد يكون تغييرًا عاديًا. السبب المكتوب في الملف هو الذي يوضح أهميته.", risk=1))
    report = latest(500, lambda row: _base(row) in _PERIODIC)
    answers.append(_answer("report", "ما آخر تقرير مالي؟", f"{filing_row(report)['label']} — {arabic_date(report['filed'])}" if report else "لم يظهر خلال 500 يوم",
                           "neutral" if report else "warn", "", report))
    return answers


async def _company(symbol: str) -> dict:
    filings = await sec_filings._filings(symbol)
    result = {"symbol": symbol, "name": sec_filings.company_name(symbol), "available": filings is not None, "complete": True,
              "source": "SEC EDGAR", "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "answers": [], "overall": None, "filings": [], "documents_read": 0, "latest_filing": None}
    if filings is None:
        return result
    today, started, events, read = sec_filings._today(), time.monotonic(), [], 0
    for filing in choose_documents(filings, today):
        found = await _read(filing) if time.monotonic() - started < TIME_BUDGET else None
        if found is None:
            result["complete"] = False
            continue
        read += 1
        events += [{"url": filing["url"], **event, "form": filing["form"], "filed": filing["filed"], "source": filing["url"]} for event in found]
    result.update(
        documents_read=read, filings=[filing_row(row) for row in filings[:120]],
        latest_filing=arabic_date(filings[0]["filed"]) if filings else None,
        answers=build_answers(filings, events, today, read, result["complete"]),
    )
    result["overall"] = overall_reading(result["answers"], result["complete"])
    if result["complete"]:
        _results[symbol] = (time.monotonic(), result)
        while len(_results) > 300:
            _results.pop(next(iter(_results)))
    return result


async def company_disclosures(query: str) -> dict:
    """Answers for one company, or up to eight names to choose from."""
    match, choices = await sec_filings.find_company(query)
    if match is None:
        return {"symbol": None, "available": choices is not None, "choices": choices or []}
    kept = _results.get(match)
    if kept and time.monotonic() - kept[0] < _CACHE_TTL:
        return kept[1]
    # Two people asking for one company share the same reading.
    task = _running.get(match)
    if task is None or task.done():
        task = _running[match] = asyncio.create_task(_company(match), name=f"disclosures-{match}")
        task.add_done_callback(lambda _: _running.pop(match, None))
    return await asyncio.shield(task)
