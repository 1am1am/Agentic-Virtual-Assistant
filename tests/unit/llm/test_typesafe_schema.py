"""Validate the local TypeSafe System One wire contract without network access."""

import json
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from app.llm.typesafe import SystemOneRequest, SystemOneResponse, retry_after_seconds

REQUEST = {
    "model": "jev-1.14.0",
    "state": {"announcement": "<announcement>Hội thảo</announcement>"},
    "questions": {
        "event": {"type": "noul", "instructions": "Có hoạt động không?"},
        "slot": {
            "type": "choice",
            "instructions": "Chọn lịch trong bài",
            "criteria": {"later": "Ngày 20", "earlier": "Ngày 12"},
        },
    },
}
RESPONSE = {
    "model": "jev-1.14.0",
    "usage": {"input_tokens": 60, "output_tokens": 12},
    "answers": {
        "event": {"type": "noul", "noul": 0.83},
        "slot": {
            "type": "choice",
            "choice": "earlier",
            "confidence": 0.9,
            "probabilities": {"later": 0.1, "earlier": 0.9},
        },
    },
}


def test_serialize_preserves_wire_option_order() -> None:
    request = SystemOneRequest.model_validate(REQUEST)
    wire = json.loads(request.serialize())
    assert list(wire["questions"]["slot"]["criteria"]) == ["later", "earlier"]
    assert SystemOneResponse.model_validate(RESPONSE).matches(request)


@pytest.mark.parametrize(
    "override",
    [
        {"model": "jev-1.13.0"},
        {"answers": {"event": {"type": "noul", "noul": 0.83}}},
        {
            "answers": {
                **RESPONSE["answers"],
                "slot": {"type": "noul", "noul": 0.83},
            }
        },
        {
            "answers": {
                **RESPONSE["answers"],
                "slot": {**RESPONSE["answers"]["slot"], "choice": "unknown"},
            }
        },
        {
            "answers": {
                **RESPONSE["answers"],
                "slot": {**RESPONSE["answers"]["slot"], "probabilities": {"earlier": 1.0}},
            }
        },
    ],
)
def test_rejects_responses_that_do_not_match_request(override: dict[str, Any]) -> None:
    request = SystemOneRequest.model_validate(REQUEST)
    assert not SystemOneResponse.model_validate(RESPONSE | override).matches(request)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -0.1, 1.1, "0.8", True])
def test_rejects_invalid_probability(value: object) -> None:
    response = deepcopy(RESPONSE)
    response["answers"]["event"]["noul"] = value
    with pytest.raises(ValidationError):
        SystemOneResponse.model_validate(response)


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("3", 3.0),
        ("Mon, 07 Dec 2026 09:00:03 GMT", 3.0),
        ("Mon, 07 Dec 2026 08:59:59 GMT", 0.0),
        ("NaN", None),
        ("bad", None),
    ],
)
def test_retry_after_supports_finite_delay_and_http_date(
    header: str, expected: float | None
) -> None:
    now = datetime(2026, 12, 7, 9, tzinfo=UTC)
    assert retry_after_seconds(header, now) == expected
