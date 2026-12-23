"""Keep customer details out of logs, and card numbers out of storage.

Two jobs, both pure text in, text out:

  scrub(text)       before a transcript line, search query, tool argument or
                    memory is STORED or handed to a side service: payment
                    cards, IBANs, card security codes and numbers a caller
                    labels as an account number keep their last four digits.
  quiet_logs()      once per process: every log message and traceback has
                    email addresses and keys in URLs masked, whoever wrote it
                    (httpx logs whole URLs, and a vendor's error often quotes
                    the customer). Fields passed as `extra=` are not touched.

Our own log lines leave names out and use email() / phone(). What scrub()
cannot do: the providers that run the live call (speech, model, voice) hear
the caller say the number, and so does whoever the caller is talking to.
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


def scrub(text):
    """`text` with card, IBAN and account numbers reduced to their last four
    digits. Anything that is not a string comes back untouched. Cards and
    IBANs must pass their own checksum, so an order or phone number is left
    alone unless the speaker called it an account number."""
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
    return _CVV.sub(lambda m: m["label"] + "[hidden]", text)


def scrub_all(value):
    """scrub() through nested dicts and lists (tool arguments, webhooks)."""
    if isinstance(value, dict):
        return {k: scrub_all(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_all(v) for v in value]
    return scrub(value)


def scrub_history(history) -> None:
    """scrub() every message of a finished call, in place, before judges
    read it."""
    for item in history.items:
        content = getattr(item, "content", None)
        if isinstance(content, list):
            item.content = [scrub(c) for c in content]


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
