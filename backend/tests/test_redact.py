"""Card and account numbers are cut to four digits before they are stored;
customer details and keys stay out of the logs."""

import logging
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


def test_helpers():
    assert redact.phone("+92 300 1234567") == "***4567"
    assert redact.phone(None) == "***"
    assert redact.email("jane@example.com") == "j***@example.com"
