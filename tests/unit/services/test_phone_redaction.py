"""Regression tests for phone-span merging and output reconstruction."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from services.data_sanitizer import redact_pii


@pytest.mark.parametrize(
    "spans, expected",
    [
        ([], "abcdefghij"),
        ([(1, 4), (1, 4)], "a{{PHONE}}efghij"),
        ([(1, 5), (3, 7)], "a{{PHONE}}hij"),
        ([(1, 7), (2, 4), (3, 6)], "a{{PHONE}}hij"),
        ([(1, 3), (3, 5)], "a{{PHONE}}{{PHONE}}fghij"),
        ([(5, 7), (1, 3)], "a{{PHONE}}de{{PHONE}}hij"),
        ([(0, 4), (3, 8), (7, 10)], "{{PHONE}}"),
    ],
)
def test_phone_spans_merge_overlaps_and_preserve_adjacent_matches(spans, expected):
    matches = [SimpleNamespace(start=start, end=end) for start, end in spans]
    # Each region reports these spans, exercising duplicate regional matches too.
    with patch("services.data_sanitizer.phonenumbers.PhoneNumberMatcher", return_value=matches):
        assert redact_pii("abcdefghij") == expected


def test_large_match_set_is_fully_redacted_without_skipping_the_suffix():
    match_count = 10000
    chunk = "xaaaaay"
    source = chunk * match_count + "safe suffix"
    matches = [
        SimpleNamespace(start=len(chunk) * index + 1, end=len(chunk) * index + len(chunk) - 1)
        for index in range(match_count)
    ]
    with patch(
        "services.data_sanitizer.phonenumbers.PhoneNumberMatcher",
        side_effect=lambda text, region: matches if region == "US" else [],
    ):
        assert redact_pii(source) == "x{{PHONE}}y" * match_count + "safe suffix"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("call +1 800 555 0199 or +1 800 555 0198", "call {{PHONE}} or {{PHONE}}"),
        ("email a@b.com then call +1 800 555 0199", "email {{EMAIL}} then call {{PHONE}}"),
        ("safe diagnostic text without numbers", "safe diagnostic text without numbers"),
    ],
)
def test_ordinary_phone_and_other_pii_redaction_remains_compatible(text, expected):
    assert redact_pii(text) == expected
