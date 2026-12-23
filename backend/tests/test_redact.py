"""Card and account numbers are cut to four digits before they are stored;
customer details and keys stay out of the logs."""

import logging
import sys
import time
import types

import pytest

import redact

CARD = "4242 4242 4242 4242"  # the payment industry's published test number


@pytest.mark.parametrize("said,kept", [
    (f"my card is {CARD} thanks", "4242"),
    ("it's 4242424242424242", "4242"),
    ("5555-5555-5555-4444, expiry 04/30", "4444"),
    ("four two four two four two four two four two four two four two four two", "4242"),
    ("my IBAN is DE89 3704 0044 0532 0130 00", "3000"),
    ("GB29NWBK60161331926819", "6819"),
    ("account number is 12345678", "5678"),
    ("my account number is 1 2 3 4 5 6 7 8", "5678"),
    ("routing number: 021000021", "0021"),
])
def test_numbers_are_cut_to_their_last_four(said, kept):
    out = redact.scrub(said)
    assert f"[number ending {kept}]" in out, out
    assert "4242 4242" not in out and "12345" not in out and "0532" not in out


def test_the_security_code_is_dropped():
    assert redact.scrub("the CVV is 123.") == "the CVV is [hidden]."


@pytest.mark.parametrize("text", [
    "order 4821 arrives on 2026-12-24 at 14:30",
    "call me on +1 (415) 555-0132",
    "my number is 03001234567",
    "tracking 1234567890123456",            # 16 digits, fails the check digit
    "id 8f2c1d4e-0000-4000-8000-00000000abcd",
    "one two three testing",
    "is my card with 4 rooms and 2 adults ok",
    "wamid 0000000000000000",
    "",
])
def test_other_numbers_are_left_alone(text):
    assert redact.scrub(text) == text


@pytest.mark.parametrize("said, stored", [
    ("my PIN is 4821", "my PIN is [hidden]"),
    ("the pin number is four eight two one", "the pin number is [hidden]"),
    ("my pin is forty eight twenty one, thanks", "my pin is [hidden], thanks"),
    ("my pin code is 1 2 3 4", "my pin code is [hidden]"),
    ("the pin for my card is 4821", "the pin for my card is [hidden]"),
    ("the passcode is 482913", "the passcode is [hidden]"),
])
def test_a_spoken_pin_is_hidden(said, stored):
    assert redact.scrub(said) == stored


@pytest.mark.parametrize("asked, said, stored", [
    ("What is your PIN?", "4 8 2 1", "[hidden]"),
    ("Could you tell me your PIN?", "it's four eight two one", "it's [hidden]"),
    ("And the security code?", "one two three", "[hidden]"),
    ("Can I have the card number?", "4242424242424243", "[number ending 4243]"),
    # The same digits after another question are something else.
    ("What is your order number?", "4821", "4821"),
    ("What is your order number?", "4242 4242 4242 4243", "4242 4242 4242 4243"),
    ("What is your phone number?", "4155550132", "4155550132"),
    ("I will never ask for your PIN. Which room?", "4821", "4821"),
    ("What is your PIN?", "12-10-2026", "12-10-2026"),
    ("What is the total?", "1500", "1500"),
])
def test_a_bare_number_is_read_by_the_question_before_it(asked, said, stored):
    assert redact.scrub(said, asked) == stored


@pytest.mark.parametrize("said", [
    "4242 4242 4242 4243",               # one digit misheard
    "4242-4242-4242-424",                # one digit missed
    "my visa is 424242424242424",
    "3782 822463 1000",
    "my card, four two four two four two four two four two four two four two four three",
])
def test_a_misheard_card_number_is_masked(said):
    out = redact.scrub(said)
    assert "[number ending " in out and "4242" not in out and "four two" not in out


@pytest.mark.parametrize("text", [
    "my order is 4242424242424243",
    "tracking 4123 4567 8901 2345",
    "reference 4000 1234 5678 9010",
    "4242424242424243",                  # nothing says it is a card: documented
    "I'll pay by card for order 48213",
    "my pin code is 560001",             # a postcode in India
    "pin it on the map at 12 Main Street",
    "that is $4821.50 on my card",
    "I paid 4821 dollars by card on 2026-12-23",
    "call me on 0300 1234567 about my card",
    "a table for four at seven thirty",
])
def test_orders_phones_dates_and_amounts_survive(text):
    assert redact.scrub(text) == text


def test_a_field_name_says_what_its_digits_are():
    args = {"pin": "4821", "cvv": 123, "orderNumber": "4242 4242 4242 4243",
            "card_number": "4242424242424243", "pin_code": "560001", "guests": 4}
    assert redact.scrub_all(args) == {
        "pin": "[hidden]", "cvv": "[hidden]", "orderNumber": "4242 4242 4242 4243",
        "card_number": "[number ending 4243]", "pin_code": "560001", "guests": 4}


def test_a_history_reads_each_answer_by_its_question():
    def msg(role, text):
        return types.SimpleNamespace(role=role, content=[text])
    items = [msg("assistant", "What is your PIN?"), msg("user", "4821"),
             msg("assistant", "And your room?"), msg("user", "4821")]
    redact.scrub_history(types.SimpleNamespace(items=items))
    assert [m.content[0] for m in items] == [
        "What is your PIN?", "[hidden]", "And your room?", "4821"]


def test_nested_values_and_histories():
    assert redact.scrub_all({"a": [CARD, 7, None]}) == {"a": ["[number ending 4242]", 7, None]}
    msg = types.SimpleNamespace(content=[f"it is {CARD}", 5])
    redact.scrub_history(types.SimpleNamespace(items=[msg, types.SimpleNamespace()]))
    assert msg.content == ["it is [number ending 4242]", 5]


def test_logs_carry_no_address_and_no_key(caplog):
    redact.quiet_logs()
    log = logging.getLogger("t")
    with caplog.at_level(logging.INFO, "t"):
        log.info(f"lookup for {'jane.doe@example.com'} failed")
        log.info('HTTP Request: %s "%d"',
                 "https://x.test/b?attendeeEmail=jane.doe%40example.com&api_key=sk-1&q=2", 200)
        log.warning("failed: %s", ValueError("no user jane.doe@example.com"))
    out = caplog.text
    assert "jane.doe" not in out and "sk-1" not in out
    assert "j***@example.com" in out and "&q=2" in out and '"200"' in out


def test_a_very_long_word_does_not_hold_the_server_up():
    """An address like this reaches the access log of anyone who can open a
    connection. It used to take 13 seconds, with every other call waiting."""
    start = time.perf_counter()
    for text in ("/" + "a" * 60_000, "a." * 30_000, "." * 60_000, "-a@" * 20_000):
        assert redact.log_text(text) == text
    for text in ("4 " * 20_000, "pin is " * 9_000, "4242 " * 12_000, "twenty " * 9_000):
        redact.scrub(text, "What is your PIN or card?")
    assert time.perf_counter() - start < 1
    assert "jane.doe" not in redact.log_text("sent to...jane.doe@example.com")


def test_a_traceback_is_masked_too():
    redact.quiet_logs()
    make = logging.getLogRecordFactory()
    try:
        raise ValueError("no user jane.doe@example.com")
    except ValueError:
        record = make("t", 40, "f", 1, "lookup failed", (), sys.exc_info())
    out = logging.Formatter().format(record)
    assert "ValueError: no user j***@example.com" in out and "jane.doe" not in out
    record = make("t", 20, "f", 1, "for %(who)s", ({"who": "jane.doe@example.com"},), None)
    assert record.getMessage() == "for j***@example.com"


def test_helpers():
    assert redact.phone("+92 300 1234567") == "***4567"
    assert redact.phone(None) == "***"
    assert redact.email("jane@example.com") == "j***@example.com"
