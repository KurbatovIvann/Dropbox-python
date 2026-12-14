"""The pick session's answer: NONE, a valid claim, or garbage."""

import pytest

from conveyor.claim import Claim, ClaimError, parse_claim


def test_none() -> None:
    assert parse_claim("Two issues are In Progress.\nNONE\n") is None
    assert parse_claim("`NONE`") is None


def test_valid_claim_on_the_last_line() -> None:
    text = 'Claimed.\n```\n{"issue": "DRO-80", "branch": "dro-80-let-a-user-download"}\n```\n'
    assert parse_claim(text) == Claim("DRO-80", "dro-80-let-a-user-download")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "I claimed DRO-80",
        "NONE, nothing eligible",
        "[1, 2]",
        '{"issue": "DRO-80"}',
        '{"issue": "DRO-80", "branch": "dro-80-x", "extra": 1}',
        '{"issue": "dro-80", "branch": "dro-80-x"}',
        '{"issue": "DRO-80", "branch": "dro-81-x"}',
        '{"issue": "DRO-80", "branch": "dro-80"}',
        '{"issue": "DRO-80", "branch": "dro-80-../../etc"}',
        '{"issue": "DRO-80", "branch": "dro-80-Upper"}',
        '{"issue": "DRO-80", "branch": "dro-80-x; rm -rf ~"}',
        '{"issue": "DRO-80", "branch": 80}',
        '{"issue": "DRO-80", "branch": "dro-80-' + "a" * 60 + '"}',
    ],
)
def test_garbage_is_refused(text: str) -> None:
    with pytest.raises(ClaimError):
        parse_claim(text)
