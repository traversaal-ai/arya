"""Keep customer details out of logs, and card numbers out of storage.

Two jobs, both pure text in, text out:

  scrub(text)       before a transcript line, search query, tool argument or
                    memory is STORED or handed to a side service: payment
                    cards, IBANs and numbers a caller labels as an account
                    number keep their last four digits; PINs and card security
                    codes are taken out whole.
  quiet_logs()      once per process: every log message and traceback has
                    email addresses and keys in URLs masked, whoever wrote it
                    (httpx logs whole URLs, and a vendor's error often quotes
                    the customer). Fields passed as `extra=` are not touched.

Our own log lines leave names out and use email() / phone(). What scrub()
cannot do: the providers that run the live call (speech, model, voice) hear
the caller say the number, and so does whoever the caller is talking to. It
also leaves a card number that fails its checksum when nothing around it says
"card" and it is not written in groups like one: the same digits could be an
order or a parcel.
"""

import logging
import re

_WORDS = {"zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3",
          "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8",
          "nine": "9"}
_D = r"(?:\d|(?i:\b(?:" + "|".join(_WORDS) + r")\b))"
_SEP = r"[ \t.,-]{0,3}"
# Thirteen to nineteen digits, typed, grouped or read out one by one.
_CARD = re.compile(rf"(?<![\d.]){_D}(?:{_SEP}{_D}){{12,18}}(?!\d)")
_IBAN = re.compile(r"\b[A-Za-z]{2}\d{2}(?:[ -]?[A-Za-z0-9]{4}){2,7}(?:[ -]?[A-Za-z0-9]{1,3})?\b")
_LABELLED = re.compile(
    r"(?i)\b(?P<label>(?:bank |checking |savings |card |routing )?"
    r"(?:account|acct|a/c|card|routing|sort code|iban)"
    r"(?:\s+(?:number|no\.?|num|code))?(?:\s*(?:is|are|:|=|#|ending in|to|of|it's|its))*\s*)"
    rf"(?P<number>{_D}(?:{_SEP}{_D}){{5,18}})(?!\d)"
)
_CVV = re.compile(
    r"(?i)\b(?P<label>(?:cvv2?|cvc2?|security code)(?:\s*(?:is|:|=|#|number))*\s*)"
    rf"(?P<number>{_D}(?:{_SEP}{_D}){{2,3}})(?!\d)"
)
# A PIN is hidden whole. People also say it in pairs: "forty eight twenty one".
_TENS = "twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
_TEENS = ("ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|"
          "eighteen|nineteen")
_N = rf"(?:\d|(?i:\b(?:{'|'.join(_WORDS)}|{_TENS}|{_TEENS})\b))"
_RUN = re.compile(rf"(?<![\d.$£€+]){_N}(?:{_SEP}{_N}){{1,24}}(?!\d)")
_SECRET_WORD = (r"pin(?:[ -]?(?:code|number|no\.?))?|pass ?code|otp|"
                r"one[ -]time (?:code|password)|verification code")
_PIN = re.compile(
    rf"(?i)\b(?P<label>(?:{_SECRET_WORD})(?:\s+(?:for|on|of)\s+(?:my|the|this)(?:\s+\w+){{1,2}}?)?"
    r"(?:[\s,]*(?:is|was|are|it's|its|it is|um|uh|:|=|#)){0,4}[\s,]*)"
    rf"(?P<number>{_N}(?:{_SEP}{_N}){{1,7}})(?!\d)"
)
# What a line has to be about before a number in it is judged by its context.
_ASKS_SECRET = re.compile(rf"(?i)\b(?:{_SECRET_WORD}|cvv2?|cvc2?|security code)\b")
_ABOUT_CARD = re.compile(
    r"(?i)\b(?:card|visa|master ?card|amex|american express|debit|credit)\b")
# Any of these, and the number is more likely to be what the word says.
_ABOUT_OTHER = re.compile(
    r"(?i)\b(?:orders?|bookings?|tracking|parcel|shipment|reference|invoice|ticket|"
    r"serial|imei|phone|mobile|cell|whatsapp|call|date|birth|born|zip|postal|"
    r"post ?code|pin ?code|dollars?|pounds?|euros?|rupees?|price|total|amount)\b")
_REFUSES = re.compile(r"(?i)\b(?:never|not|don't|doesn't|won't|without|no need)\b")
_DATE = re.compile(r"\d{4}-\d\d-\d\d|\d{1,2}[-.]\d{1,2}[-.](?:\d{2}|\d{4})")
# Written the way it stands on the card, give or take a digit: 4-4-4-4 or
# 4-6-5. Other numbers of this length are not grouped like this.
_CARD_SHAPE = re.compile(
    r"(?<![\d+])(?<!\d[ -])(?:[2-6]\d{3}([ -])\d{4}\1\d{4}\1\d{3,5}"
    r"|3[47]\d\d([ -])\d{6}\2\d{4,6})(?![ -]?\d)")


def _digits(text: str) -> str:
    return "".join(
        _WORDS.get(t.lower(), t) for t in re.findall(r"\d|[A-Za-z]+", text)
    )


def _luhn(digits: str) -> bool:
    total = 0
    for i, c in enumerate(reversed(digits)):
        n = int(c) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def _iban_ok(text: str) -> bool:
    s = re.sub(r"[ -]", "", text).upper()
    if not 15 <= len(s) <= 34:
        return False
    return int("".join(str(int(c, 36)) for c in s[4:] + s[:4])) % 97 == 1


def _keep4(digits: str) -> str:
    return f"[number ending {digits[-4:]}]"


def _spoken_len(text: str) -> int:
    """How many digits were said: "forty eight" is two, not one per word."""
    n, after_tens = 0, False
    for t in re.findall(r"\d|[a-z]+", text.lower()):
        tens = t in _TENS.split("|")
        if not (after_tens and _WORDS.get(t, "0") != "0"):
            n += 2 if tens or t in _TEENS.split("|") else 1
        after_tens = tens
    return n


def _pin(m) -> str:
    n = _spoken_len(m["number"])
    # In India a "pin code" is a postcode, and it has six digits.
    postcode = n == 6 and re.match(r"(?i)pin[ -]?code", m["label"])
    return m.group(0) if n < 4 or postcode else m["label"] + "[hidden]"


def _by_context(text: str, asked: str) -> str:
    """Numbers that only their surroundings give away: a card number with a
    digit misheard, and the bare answer to "what is your PIN?"."""
    other = _ABOUT_OTHER.search(asked) and not _ABOUT_CARD.search(asked)
    text = _CARD_SHAPE.sub(
        lambda m: m.group(0)
        if other or _ABOUT_OTHER.search(text, max(0, m.start() - 40), m.start())
        else _keep4(_digits(m.group(0))), text)
    if _ABOUT_OTHER.search(text):
        return text
    asked = asked if not (_ABOUT_OTHER.search(asked) or _REFUSES.search(asked)) else ""
    card = _ABOUT_CARD.search(text) or _ABOUT_CARD.search(asked)
    secret = _ASKS_SECRET.search(asked)
    if not card and not secret:
        return text

    def run(m):
        said = m.group(0)
        n = _spoken_len(said)
        if card and 13 <= n <= 19 and _digits(said)[:1] in tuple("23456"):
            return _keep4(_digits(said))
        if secret and 3 <= n <= 8 and not _DATE.fullmatch(said):
            return "[hidden]"
        return said

    return _RUN.sub(run, text)


def scrub(text, asked: str = ""):
    """`text` with card, IBAN and account numbers reduced to their last four
    digits and PINs and security codes removed. Anything that is not a string
    comes back untouched. A card or IBAN must pass its own checksum, look like
    one, or be spoken of as one, so an order or phone number is left alone.
    `asked` is the line before it, when that was the other speaker's: "What is
    your PIN?" is what makes "4 8 2 1" a PIN."""
    if not isinstance(text, str) or len(text) < 3:
        return text

    def card(m):
        d = _digits(m.group(0))
        return _keep4(d) if _luhn(d) and len(set(d)) > 1 else m.group(0)

    text = _IBAN.sub(
        lambda m: _keep4(re.sub(r"[ -]", "", m.group(0))) if _iban_ok(m.group(0)) else m.group(0),
        text)
    text = _CARD.sub(card, text)
    text = _LABELLED.sub(lambda m: m["label"] + _keep4(_digits(m["number"])), text)
    text = _CVV.sub(lambda m: m["label"] + "[hidden]", text)
    return _by_context(_PIN.sub(_pin, text), asked or "")


_SECRET_FIELD = re.compile(
    r"(?i)(?:^|_|card)(?:pin|pin_?number|cvv2?|cvc2?|security_?code|pass_?code|otp)$")


def _field(name) -> str:
    """"orderNumber" and "order_number" as words, to read a value by."""
    return re.sub(r"[_\W]+", " ", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(name)))


def scrub_all(value, name: str = ""):
    """scrub() through nested dicts and lists (tool arguments, webhooks). A
    field called pin or cvv is hidden by its name, and the digits in one
    called order_number are left as they are."""
    if isinstance(value, dict):
        return {k: "[hidden]" if isinstance(v, (str, int)) and not isinstance(v, bool)
                and _SECRET_FIELD.search(str(k)) and re.fullmatch(r"\W*(?:\d\W*){3,8}", str(v))
                else scrub_all(v, _field(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_all(v, name) for v in value]
    return scrub(value, name)


def scrub_history(history) -> None:
    """scrub() every message of a finished call, in place, before judges
    read it."""
    asked = ""
    for item in history.items:
        content = getattr(item, "content", None)
        if isinstance(content, list):
            said = " ".join(c for c in content if isinstance(c, str))
            user = getattr(item, "role", None) == "user"
            item.content = [scrub(c, asked if user else "") for c in content]
            if not user:
                asked = said


# ─── logs ────────────────────────────────────────────────────────────────────

# The lookbehind lets a match start only where a word starts. Without it every
# letter of a long unbroken word is tried in turn, and one request with a very
# long address holds the whole server up while its log line is written.
_EMAIL = re.compile(
    r"(?<![\w.+-])(\.*[\w+-])[\w.+-]*(@|%40)([\w-]+(?:\.[\w-]+)+)")
_URL_SECRET = re.compile(
    r"(?i)([?&](?:api_?key|key|token|access_token|admin|code|state|secret|sig(?:nature)?)=)[^&\s\"']+")


def email(address: str | None) -> str:
    return _EMAIL.sub(r"\1***\2\3", address or "") or "nobody"


def phone(number: str | None) -> str:
    d = re.sub(r"\D", "", number or "")
    return f"***{d[-4:]}" if len(d) > 4 else "***"


def log_text(text: str) -> str:
    return _URL_SECRET.sub(r"\1***", _EMAIL.sub(r"\1***\2\3", text))


_quiet = False


def quiet_logs() -> None:
    global _quiet
    if _quiet:
        return
    _quiet = True
    make = logging.getLogRecordFactory()
    tracebacks = logging.Formatter()

    def clean(v):
        if isinstance(v, str):
            return log_text(v)
        # httpx passes its URL object; exceptions are passed as themselves.
        if isinstance(v, BaseException) or type(v).__name__ == "URL":
            return log_text(str(v))
        return v

    def factory(*args, **kwargs):
        record = make(*args, **kwargs)
        record.msg = clean(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(clean(a) for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: clean(v) for k, v in record.args.items()}
        if record.exc_info and record.exc_info[0]:
            # A traceback ends with the error's own text. Both formatters in
            # use (logging's and LiveKit's JSON one) print exc_text as is.
            record.exc_text = log_text(tracebacks.formatException(record.exc_info))
            record.exc_info = None
        return record

    logging.setLogRecordFactory(factory)
