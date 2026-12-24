"""Rule-based multilingual work utterance parser and fair-wage calculator."""

from __future__ import annotations

import re
from typing import Any

# Convert Devanagari, Bengali, Tamil, and Telugu digits to ASCII 0-9
INDIC_DIGITS = str.maketrans(
    "०१२३४५६७८९"
    "০১২৩৪৫৬৭৮৯"
    "௦௧௨௩௪௫௬௭௮௯"
    "౦౧౨౩౪౫౬౭౮౯",
    "0123456789" * 4,
)

FAIR_WAGE_RATES: dict[str, tuple[int, int]] = {
    "painter": (700, 900),
    "mason": (800, 1000),
    "labourer": (500, 700),
    "driver": (600, 900),
    "cleaner": (400, 600),
}

NUMBER_WORDS: dict[str, int] = {
    # English
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
    # Hindi / Marathi (Latin)
    "shunya": 0,
    "ek": 1,
    "do": 2,
    "don": 2,
    "teen": 3,
    "chaar": 4,
    "char": 4,
    "paanch": 5,
    "panch": 5,
    "chhah": 6,
    "chhe": 6,
    "che": 6,
    "saha": 6,
    "saat": 7,
    "sat": 7,
    "aath": 8,
    "ath": 8,
    "nau": 9,
    "das": 10,
    "daha": 10,
    "gyarah": 11,
    "barah": 12,
    "baarah": 12,
    "terah": 13,
    "chaudah": 14,
    "pandrah": 15,
    "solah": 16,
    "satrah": 17,
    "atharah": 18,
    "unnis": 19,
    "bees": 20,
    "pachees": 25,
    "tees": 30,
    "chalis": 40,
    "pachaas": 50,
    "pachas": 50,
    "pannas": 50,
    "saath": 60,
    "sattar": 70,
    "assi": 80,
    "nabbe": 90,
    # Hindi / Marathi (Devanagari)
    "शून्य": 0,
    "एक": 1,
    "दो": 2,
    "दोन": 2,
    "तीन": 3,
    "चार": 4,
    "पांच": 5,
    "पाँच": 5,
    "पाच": 5,
    "छह": 6,
    "छे": 6,
    "सहा": 6,
    "सात": 7,
    "आठ": 8,
    "नौ": 9,
    "नऊ": 9,
    "दस": 10,
    "दहा": 10,
    "ग्यारह": 11,
    "बारह": 12,
    "तेरह": 13,
    "चौदह": 14,
    "पंद्रह": 15,
    "सोलह": 16,
    "सत्रह": 17,
    "अठारह": 18,
    "उन्नीस": 19,
    "बीस": 20,
    "पच्चीस": 25,
    "तीस": 30,
    "चालीस": 40,
    "पचास": 50,
    "पन्नास": 50,
    "साठ": 60,
    "सत्तर": 70,
    "अस्सी": 80,
    "नब्बे": 90,
    "शंभर": 100,
    "दोसौ": 200,
    "तीनसौ": 300,
    "चारसौ": 400,
    "पांचसौ": 500,
    "छहसौ": 600,
    "सातसौ": 700,
    "आठसौ": 800,
    "नौसौ": 900,
    # Telugu (Script & Latin)
    "ఒక": 1,
    "ఒకటి": 1,
    "రెండు": 2,
    "మూడు": 3,
    "నాలుగు": 4,
    "అయిదు": 5,
    "ఐదు": 5,
    "ఆరు": 6,
    "ఏడు": 7,
    "ఎనిమిది": 8,
    "తొమ్మిది": 9,
    "పది": 10,
    "పన్నెండు": 12,
    "ఇరవై": 20,
    "ముప్పై": 30,
    "నలభై": 40,
    "యాభై": 50,
    "అరవై": 60,
    "డెబ్భై": 70,
    "ఎనభై": 80,
    "తొంభై": 90,
    "రెండువందలు": 200,
    "రెండొందలు": 200,
    "మూడువందలు": 300,
    "మూడొందలు": 300,
    "నాలుగువందలు": 400,
    "నాలుగొందలు": 400,
    "ఐదువందలు": 500,
    "ఐదొందలు": 500,
    "ఆరువందలు": 600,
    "ఆరొందలు": 600,
    "ఏడువందలు": 700,
    "ఏడొందలు": 700,
    "ఎనిమిదివందలు": 800,
    "ఎనిమిదొందలు": 800,
    "తొమ్మిదివందలు": 900,
    "okati": 1,
    "rendu": 2,
    "moodu": 3,
    "naalugu": 4,
    "aidu": 5,
    "aaru": 6,
    "yedu": 7,
    "enimidi": 8,
    "tommidi": 9,
    "padi": 10,
    "yabhai": 50,
    # Tamil (Script & Latin)
    "ஒன்று": 1,
    "ஒண்ணு": 1,
    "ஒரு": 1,
    "இரண்டு": 2,
    "ரெண்டு": 2,
    "மூன்று": 3,
    "மூணு": 3,
    "நான்கு": 4,
    "நாலு": 4,
    "ஐந்து": 5,
    "அஞ்சு": 5,
    "ஆறு": 6,
    "ஏழு": 7,
    "எட்டு": 8,
    "ஒன்பது": 9,
    "பத்து": 10,
    "பன்னிரண்டு": 12,
    "இருபது": 20,
    "முப்பது": 30,
    "நாற்பது": 40,
    "ஐம்பது": 50,
    "அறுபது": 60,
    "எழுபது": 70,
    "எண்பது": 80,
    "தொண்ணூறு": 90,
    "இருநூறு": 200,
    "முந்நூறு": 300,
    "நானூறு": 400,
    "ஐநூறு": 500,
    "அறுநூறு": 600,
    "எழுநூறு": 700,
    "எண்ணூறு": 800,
    "தொள்ளாயிரம்": 900,
    "onnu": 1,
    "onru": 1,
    "oru": 1,
    "irandu": 2,
    "moonu": 3,
    "moondru": 3,
    "naalu": 4,
    "naanku": 4,
    "anju": 5,
    "aindhu": 5,
    "ezhu": 7,
    "ettu": 8,
    "onbathu": 9,
    "paththu": 10,
    "aimbathu": 50,
    "ainooru": 500,
    "arunooru": 600,
    # Bengali
    "এক": 1,
    "দুই": 2,
    "তিন": 3,
    "চার": 4,
    "পাঁচ": 5,
    "ছয়": 6,
    "সাত": 7,
    "আট": 8,
    "নয়": 9,
    "দশ": 10,
    "পঞ্চাশ": 50,
}

MULTIPLIERS: dict[str, int] = {
    "hundred": 100,
    "sau": 100,
    "सौ": 100,
    "వంద": 100,
    "వందల": 100,
    "వందలు": 100,
    "నూరు": 100,
    "vandalu": 100,
    "nooru": 100,
    "நூறு": 100,
    "நூற்றி": 100,
    "நூற்று": 100,
    "শো": 100,
    "thousand": 1000,
    "hazaar": 1000,
    "hajar": 1000,
    "हजार": 1000,
    "हज़ार": 1000,
    "వెయ్యి": 1000,
    "వేల": 1000,
    "వేలు": 1000,
    "veyyi": 1000,
    "ஆயிரம்": 1000,
    "aayiram": 1000,
    "হাজার": 1000,
}

CONNECTORS = {"and", "aur", "और", "మరియు", "மற்றும்"}

HOURS_WORDS = (
    "hours",
    "hour",
    "hrs",
    "hr",
    # Hindi
    "ghante",
    "ghanta",
    "ghanto",
    "घंटे",
    "घंटा",
    "घंटों",
    # Telugu
    "gantalu",
    "ganta",
    "గంటలు",
    "గంట",
    # Tamil
    "mani neram",
    "mani",
    "மணி நேரம்",
    "மணிநேரம்",
    "மணி",
    # Bengali
    "ghonta",
    "ঘণ্টা",
    "ঘন্টা",
    # Marathi
    "taas",
    "tas",
    "तास",
    # Gujarati
    "kalak",
    "kallaak",
    "કલાક",
    # Kannada
    "gante",
    "ಗಂಟೆ",
    # Malayalam
    "manikkoor",
    "manikoor",
    "മണിക്കൂർ",
    # Punjabi
    "ਘੰਟੇ",
    "ਘੰਟਾ",
)

RUPEE_WORDS = (
    "rupees",
    "rupee",
    "rs",
    "inr",
    "bucks",
    # Hindi / Marathi / Bengali / Gujarati / Punjabi
    "rupaye",
    "rupaiya",
    "rupay",
    "rupiya",
    "rupiye",
    "taka",
    "रुपये",
    "रुपया",
    "रुपए",
    "टका",
    "টাকা",
    "রুপি",
    "રૂપિયા",
    "ਰੁਪਏ",
    # Telugu
    "rupayalu",
    "rupai",
    "రూపాయలు",
    "రూపాయల",
    "రూపాయి",
    # Tamil
    "roobai",
    "rubai",
    "ரூபாய்",
    "ரூபா",
    # Kannada
    "rupaayi",
    "ರೂపాయి",
    "ರೂಪಾಯಿ",
    # Malayalam
    "roopa",
    "rupa",
    "രൂപ",
)

SKILL_KEYWORDS: dict[str, tuple[str, ...]] = {
    "painter": (
        "painter",
        "painting",
        "paint",
        "putai",
        "rang",
        "पेंटर",
        "पुताई",
        "रंग",
        "పెయింటర్",
        "పెయింటింగ్",
        "பெயிண்டர்",
        "பெயிண்டிங்",
        "பெயிண்ட்",
        "রং",
        "পেইন্টার",
    ),
    "mason": (
        "mason",
        "masonry",
        "rajmistri",
        "mistri",
        "plaster",
        "brick",
        "राजमिस्त्री",
        "मिस्त्री",
        "మేస్త్రి",
        "తాపీ",
        "மேஸ்திரி",
        "கொத்தனார்",
        "রাজমিস্ত্রি",
        "गवंडी",
    ),
    "labourer": (
        "labourer",
        "laborer",
        "labour",
        "labor",
        "helper",
        "mazdoor",
        "majdoor",
        "beldar",
        "coolie",
        "मजदूर",
        "हेल्पर",
        "కూలీ",
        "హెల్పర్",
        "கூலி",
        "ஹெல்பர்",
        "মজুর",
        "मजूर",
    ),
    "driver": (
        "driver",
        "driving",
        "tempo",
        "truck",
        "ड्राइवर",
        "డ్రైవర్",
        "டிரைவர்",
        "ড্রাইভার",
        "ड्रायव्हर",
    ),
    "cleaner": (
        "cleaner",
        "cleaning",
        "safai",
        "sweep",
        "housekeeping",
        "सफाई",
        "క్లీనర్",
        "சுத்தம்",
        "ক্লিনার",
        "साफसफाई",
    ),
}

LEADING_FILLERS = {
    "today",
    "yesterday",
    "aaj",
    "kal",
    "आज",
    "कल",
    "i",
    "worked",
    "work",
    "working",
    "did",
    "earned",
    "got",
    "made",
    "maine",
    "मैंने",
    "hamne",
    "हमने",
    "nenu",
    "kaam",
    "काम",
    "pani",
    "kiya",
    "किया",
    "the",
    "a",
    "an",
    # Telugu
    "ee",
    "roju",
    "eroju",
    "ninna",
    "ఈ",
    "రోజు",
    "ఈరోజు",
    "నిన్న",
    "నేను",
    "పని",
    "చేశాను",
    "చేసాను",
    # Tamil
    "indru",
    "innaiku",
    "naan",
    "netru",
    "இன்று",
    "இன்னைக்கு",
    "நான்",
    "நேற்று",
    "வேலை",
    "செய்தேன்",
    "பண்ணேன்",
    # Marathi / Bengali
    "mi",
    "मी",
    "aami",
    "ami",
    "aj",
    "আমি",
    "আজ",
    "কাজ",
}

TRAILING_STOP_WORDS = {
    "today",
    "yesterday",
    "aaj",
    "kal",
    "आज",
    "कल",
    "hours",
    "hour",
    "hrs",
    "hr",
    "rupees",
    "rupee",
    "rs",
    "as",
    "for",
    "at",
    "with",
    "from",
    "under",
    "and",
    "got",
    "earned",
    "doing",
    "work",
    "worked",
    "working",
    "site",
    "place",
    "kaam",
    "pani",
    "velai",
    "painter",
    "painting",
    "paint",
    "mason",
    "labourer",
    "laborer",
    "labour",
    "helper",
    "driver",
    "cleaner",
    "half",
    "day",
    "ghante",
    "ghanta",
    "घंटे",
    "घंटा",
    "gantalu",
    "ganta",
    "గంటలు",
    "గంట",
    "mani",
    "மணி",
}

WRONG_DIRECTION_PATTERN = re.compile(
    r"(?:^|\b)(?:i\s+(?:gave|paid|lent|sent)|gave|paid|lent|maine\s+.+?\s+ko\s+.+?\s+(?:diya|diye|di))\b",
    re.IGNORECASE | re.UNICODE,
)


def _strip_filler_words(candidate: str) -> str:
    """Clean leading/trailing punctuation and filler tokens from an employer name."""
    cleaned = re.sub(r"^[\s,.;:!?\"'()-]+|[\s,.;:!?\"'()-]+$", "", candidate)
    tokens = cleaned.split()
    while tokens and tokens[0].lower().strip(",.;:!?") in LEADING_FILLERS:
        tokens.pop(0)
    while tokens and tokens[-1].lower().strip(",.;:!?") in TRAILING_STOP_WORDS:
        tokens.pop()
    result = " ".join(tokens)
    result = re.sub(r"^[\s,.;:!?\"'()-]+|[\s,.;:!?\"'()-]+$", "", result)
    low = result.lower()
    if low in TRAILING_STOP_WORDS or low in LEADING_FILLERS:
        return ""
    if re.fullmatch(r"[\d.]+", result):
        return ""
    return result


def _looks_like_quantity_phrase(tokens: list[str]) -> bool:
    """Return True if a captured preposition group is a quantity (e.g. 'eight hours'), not a name like 'Das'."""
    if not tokens:
        return True
    first = tokens[0].lower().strip(",.;:!?")
    if re.fullmatch(r"[\d.,]+", first) or first in {"half", "full", "rupees", "rs"}:
        return True
    if (first in NUMBER_WORDS or first in MULTIPLIERS) and len(tokens) >= 2:
        second = tokens[1].lower().strip(",.;:!?")
        if (
            second in HOURS_WORDS
            or second in RUPEE_WORDS
            or second in MULTIPLIERS
            or second in NUMBER_WORDS
            or second in TRAILING_STOP_WORDS
        ):
            return True
    return False


def _extract_employer(original_text: str) -> str:
    """Extract employer name from original text to preserve names with number words."""
    # 1. Indian-language postposition patterns (name comes before marker)
    place_match = re.search(
        r"([^\n,.;!?]+?)\s+(?:"
        r"ke\s+yahan|ke\s+yaha|ke\s+paas|ke\s+pas|ke\s+saath|ke\s+sath|ke\s+liye|ki\s+jagah|"
        r"के\s+यहाँ|के\s+यहां|के\s+पास|के\s+यहा|के\s+साथ|के\s+लिए|"
        r"(?:gaari|gari|garu)\s+(?:daggara|daggar|vadda)|గారి\s+(?:దగ్గర|వద్ద)|"
        r"daggara|daggar|vadda|kosam|దగ్గర|వద్ద|కోసం|"
        r"kitta|idam|veettil|veetla|கிட்ட|இடம்|வீட்டில்|வீட்ல|"
        r"kade|javal|कडे|जवळ|"
        r"er\s+kachhe|kachhe|কাছে"
        r")(?=\s|$|[,.;!?])",
        original_text,
        flags=re.IGNORECASE | re.UNICODE,
    )
    if place_match:
        name = _strip_filler_words(place_match.group(1))
        if name:
            return name

    # 2. Tamil attached suffixes: "சர்மாவிடம்", "ராஜுவிடம்", "ரமேஷிடம்", "முருகனிடம்", "ராஜுகிட்ட"
    tamil_vadam = re.search(
        r"([^\s,.;!?]+?)(?:விடம்|கிட்ட)(?=\s|$|[,.;!?])",
        original_text,
        flags=re.UNICODE,
    )
    if tamil_vadam:
        name = _strip_filler_words(tamil_vadam.group(1))
        if name:
            return name

    tamil_idam = re.search(
        r"([^\s,.;!?]+?)\u0BBFடம்(?=\s|$|[,.;!?])",
        original_text,
        flags=re.UNICODE,
    )
    if tamil_idam:
        stem = tamil_idam.group(1) + "\u0BCD"
        name = _strip_filler_words(stem)
        if name:
            return name

    # 3. English "for / at / with / from / under" patterns (zero-width lookahead so overlapping prepositions aren't skipped)
    for match in re.finditer(
        r"(?=(?:^|\s)(?:for|at|with|from|under)\s+([^\d,;\n!?]+))",
        original_text,
        flags=re.IGNORECASE | re.UNICODE,
    ):
        raw = match.group(1)
        parts = raw.split()
        if _looks_like_quantity_phrase(parts):
            continue
        kept: list[str] = []
        for word in parts:
            low = word.lower().strip(",.;:!?")
            if low in TRAILING_STOP_WORDS:
                break
            kept.append(word)
        name = _strip_filler_words(" ".join(kept))
        if name:
            return name

    # 4. Fallback: clean leading name before the first digit if speaker omitted prepositions
    #    e.g. "Sharma 8 hours 600 rupees"
    before_digit = re.split(r"\d", original_text, maxsplit=1)[0]
    candidate = _strip_filler_words(before_digit)
    if candidate:
        cand_tokens = [
            t for t in candidate.split()
            if t.lower().strip(",.;:!?") not in NUMBER_WORDS
            and t.lower().strip(",.;:!?") not in MULTIPLIERS
        ]
        if 1 <= len(cand_tokens) <= 3:
            cleaned = _strip_filler_words(" ".join(cand_tokens))
            if cleaned and not _extract_skill(cleaned.lower()):
                return cleaned

    return ""


def _convert_number_words(text: str, protected_name: str = "") -> str:
    """Convert English and Indian-language number words (including compounds) into digits."""
    protected_tokens = {
        tok.lower().strip(",.;:!?") for tok in protected_name.split() if tok.strip()
    }
    sep_re = r"([^\w\u0900-\u0D7F]+)"
    parts = re.split(sep_re, text, flags=re.UNICODE)

    def flush_number(total: int, current: int, pending_digits: bool) -> list[str]:
        if not pending_digits:
            return []
        return [str(total + current)]

    out: list[str] = []
    total = 0
    current = 0
    in_number = False
    pending_sep: list[str] = []
    connector_buf: list[str] = []

    i = 0
    while i < len(parts):
        tok = parts[i]
        is_sep = tok == "" or bool(re.fullmatch(sep_re, tok, flags=re.UNICODE))

        if is_sep:
            if in_number:
                pending_sep.append(tok)
            else:
                out.append(tok)
            i += 1
            continue

        low = tok.lower()
        is_protected = low in protected_tokens

        if not is_protected and low in NUMBER_WORDS:
            val = NUMBER_WORDS[low]
            if not in_number:
                in_number = True
                total = 0
                current = val
                pending_sep = []
                connector_buf = []
            else:
                can_combine = (
                    current == 0
                    or (current % 100 == 0 and val < 100)
                    or (current >= 20 and current % 10 == 0 and val < 10)
                )
                if can_combine:
                    current += val
                    pending_sep = []
                    connector_buf = []
                else:
                    out.extend(flush_number(total, current, True))
                    out.extend(connector_buf)
                    out.extend(pending_sep)
                    total = 0
                    current = val
                    pending_sep = []
                    connector_buf = []
            i += 1
            continue

        if not is_protected and low in MULTIPLIERS:
            mult = MULTIPLIERS[low]
            if not in_number:
                in_number = True
                total = 0
                current = 1
            if mult == 100:
                current = (current or 1) * 100
            else:
                total += (current or 1) * mult
                current = 0
            pending_sep = []
            connector_buf = []
            i += 1
            continue

        if in_number and low in CONNECTORS:
            j = i + 1
            while j < len(parts) and (
                parts[j] == ""
                or re.fullmatch(sep_re, parts[j], flags=re.UNICODE)
            ):
                j += 1
            if j < len(parts):
                nxt = parts[j].lower()
                if nxt not in protected_tokens and (nxt in NUMBER_WORDS or nxt in MULTIPLIERS):
                    connector_buf.extend(pending_sep)
                    connector_buf.append(tok)
                    pending_sep = []
                    i += 1
                    continue

        if in_number:
            out.extend(flush_number(total, current, True))
            out.extend(connector_buf)
            out.extend(pending_sep)
            in_number = False
            total = 0
            current = 0
            pending_sep = []
            connector_buf = []

        out.append(tok)
        i += 1

    if in_number:
        out.extend(flush_number(total, current, True))
        out.extend(connector_buf)
        out.extend(pending_sep)

    return "".join(out)


def _extract_skill(text_lower: str) -> str:
    """Match a skill from known keywords across languages."""
    for skill, keywords in SKILL_KEYWORDS.items():
        for kw in keywords:
            if re.search(rf"(?<![\w\u0900-\u0D7F]){re.escape(kw)}(?![\w\u0900-\u0D7F])", text_lower, flags=re.UNICODE):
                return skill
    return ""


def _parse_number(token: str) -> float | int:
    val = float(token)
    return int(val) if val.is_integer() else round(val, 2)


def parse_work_text(text: str) -> dict[str, Any]:
    """Parse spoken or typed text into {employer, hours, amount, skill}."""
    raw = (text or "").strip()
    if not raw:
        return {"employer": "", "hours": None, "amount": None, "skill": ""}

    # Guard against wrong-direction statements such as "I gave Mehta 100"
    if WRONG_DIRECTION_PATTERN.search(raw):
        return {"employer": "", "hours": None, "amount": None, "skill": ""}

    employer = _extract_employer(raw)

    normalized = raw.lower().translate(INDIC_DIGITS)
    # Remove thousands-separator commas inside numbers e.g. 1,200 -> 1200
    normalized = re.sub(r"(?<=\d),(?=\d{2,3}(?!\d))", "", normalized)
    normalized = normalized.replace("₹", " rupees ").replace("৳", " taka ")
    normalized = _convert_number_words(normalized, protected_name=employer)
    normalized = re.sub(r"\s+", " ", normalized).strip()

    skill = _extract_skill(normalized)

    # Extract hours
    hours: float | int | None = None
    hours_alt = "|".join(re.escape(w) for w in HOURS_WORDS)
    hours_match = re.search(
        rf"(\d+(?:\.\d+)?)\s*(?:{hours_alt})(?![\w\u0900-\u0D7F])",
        normalized,
        flags=re.UNICODE,
    )
    if hours_match:
        hours = _parse_number(hours_match.group(1))
    elif re.search(
        r"(?<![\w\u0900-\u0D7F])(?:half[\s-]+day|aadha\s+din|adha\s+din|ardha\s+dinam|आधा\s+दिन|"
        r"sagam\s+roju|సగం\s+రోజు|అర\s+రోజు|arai\s+naal|அரை\s+நாள்|"
        r"ardha\s+divas|अर्धा\s+दिवस|ordhek\s+din|অর্ধেক\s+দিন)(?![\w\u0900-\u0D7F])",
        normalized,
        flags=re.UNICODE,
    ):
        hours = 4

    # Extract amount: number followed by a rupee word, or after currency prefix
    amount: float | int | None = None
    rupee_alt = "|".join(re.escape(w) for w in RUPEE_WORDS)
    amt_after_match = re.search(
        rf"(\d+(?:\.\d+)?)\s*(?:{rupee_alt})(?![\w\u0900-\u0D7F])",
        normalized,
        flags=re.UNICODE,
    )
    if amt_after_match:
        amount = _parse_number(amt_after_match.group(1))
    else:
        amt_prefix_match = re.search(
            r"(?<![\w\u0900-\u0D7F])(?:rs\.?|rupees|rupee|रु\.?|रू\.?|రూ\.?|ரூ\.?|ரூபாய்|টাকা)\s*(\d+(?:\.\d+)?)",
            normalized,
            flags=re.UNICODE,
        )
        if amt_prefix_match:
            amount = _parse_number(amt_prefix_match.group(1))

    # Fallback for amount: largest other number >= 50 that is not hours
    if amount is None:
        all_nums = [_parse_number(m.group(1)) for m in re.finditer(r"(\d+(?:\.\d+)?)", normalized)]
        candidates = []
        used_hours = False
        for num in all_nums:
            if hours is not None and not used_hours and num == hours:
                used_hours = True
                continue
            if num >= 50:
                candidates.append(num)
        if candidates:
            amount = max(candidates)

    return {
        "employer": employer,
        "hours": hours,
        "amount": amount,
        "skill": skill,
    }


def calculate_fair_wage(skill: str, hours: float, amount: float) -> dict[str, Any]:
    """Return illustrative sample fair-wage range scaled to hours and below_range flag."""
    clean_skill = (skill or "").strip().lower()
    if clean_skill not in FAIR_WAGE_RATES or hours <= 0:
        return {
            "skill": clean_skill,
            "hours": hours,
            "amount": amount,
            "low": None,
            "high": None,
            "below_range": False,
            "known_skill": False,
        }

    base_low, base_high = FAIR_WAGE_RATES[clean_skill]
    scaled_low = base_low * hours / 8.0
    scaled_high = base_high * hours / 8.0
    below_range = amount < scaled_low
    return {
        "skill": clean_skill,
        "hours": hours,
        "amount": amount,
        "low": int(round(scaled_low)),
        "high": int(round(scaled_high)),
        "base_low": base_low,
        "base_high": base_high,
        "below_range": below_range,
        "known_skill": True,
    }
