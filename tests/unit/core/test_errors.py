"""AppError hierarchy: one class per code in IO rules §8.1 / docs/03 §9. No database needed."""

import pytest

from app.core import errors
from app.core.errors import AppError

# (class name, code, HTTP status) copied from docs/handoff/Module_IO_Rules.md §8.1.
EXPECTED = [
    ("ValidationError", "VALIDATION_ERROR", 422),
    ("NotFoundError", "NOT_FOUND", 404),
    ("UnauthenticatedError", "UNAUTHENTICATED", 401),
    ("InvalidTransitionError", "INVALID_TRANSITION", 409),
    ("InvalidStateError", "INVALID_STATE", 409),
    ("NoticeTargetNotFoundError", "NOTICE_TARGET_NOT_FOUND", 422),
    ("TaskClosedError", "TASK_CLOSED", 409),
    ("NotSubmitterError", "NOT_SUBMITTER", 403),
    ("DuplicateFeedbackError", "DUPLICATE_FEEDBACK", 409),
    ("UnsupportedSourceError", "UNSUPPORTED_SOURCE", 422),
    ("FetchFailedError", "FETCH_FAILED", 422),
    ("BlockedUrlError", "BLOCKED_URL", 422),
    ("TextTooShortError", "TEXT_TOO_SHORT", 422),
    ("TextTooLongError", "TEXT_TOO_LONG", 422),
    ("LLMUnavailableError", "LLM_UNAVAILABLE", 503),
    ("LLMOutputInvalidError", "LLM_INVALID_OUTPUT", 502),
    ("CalendarNotConfiguredError", "CALENDAR_NOT_CONFIGURED", 503),
    ("CalendarAuthExpiredError", "CALENDAR_AUTH_EXPIRED", 409),
    ("CalendarUnavailableError", "CALENDAR_UNAVAILABLE", 503),
    ("RateLimitedError", "RATE_LIMITED", 429),
]


def _public_error_classes() -> set[str]:
    return {
        name
        for name, value in vars(errors).items()
        if isinstance(value, type) and issubclass(value, AppError) and not name.startswith("_")
    }


def test_every_class_in_the_spec_exists_and_nothing_else() -> None:
    """A new class (IO-53 forbids inventing codes) must come with a spec change and a table row."""
    assert _public_error_classes() == {name for name, _, _ in EXPECTED} | {"AppError"}


@pytest.mark.parametrize(("name", "code", "status"), EXPECTED)
def test_code_status_and_default_message(name: str, code: str, status: int) -> None:
    error = getattr(errors, name)()
    assert isinstance(error, AppError)
    assert isinstance(error, Exception)
    assert error.code == code
    assert error.status == status
    assert error.message_vi.endswith(".")
    assert str(error) == error.message_vi
    assert error.details is None


def test_codes_and_messages_are_unique() -> None:
    instances = [getattr(errors, name)() for name, _, _ in EXPECTED] + [AppError()]
    assert len({e.code for e in instances}) == len(instances)
    assert len({e.message_vi for e in instances}) == len(instances)


def test_default_messages_are_vietnamese() -> None:
    """Each default carries at least one Vietnamese diacritic letter (IO-11)."""
    diacritics = set("ăâđêôơưáàảãạéèẻẽẹíìỉĩịóòỏõọúùủũụýỳỷỹỵ")
    for name, _, _ in EXPECTED:
        text = getattr(errors, name)().message_vi.lower()
        assert diacritics & set(text), name


def test_base_error_is_internal_500() -> None:
    error = AppError()
    assert (error.code, error.status) == ("INTERNAL", 500)
    assert error.message_vi


def test_base_error_accepts_all_four_arguments() -> None:
    error = AppError("CUSTOM", "Lỗi tùy chỉnh.", 418, {"k": "v"})
    assert (error.code, error.message_vi, error.status, error.details) == (
        "CUSTOM",
        "Lỗi tùy chỉnh.",
        418,
        {"k": "v"},
    )


def test_subclass_custom_message_and_details() -> None:
    error = errors.ValidationError("Tiêu đề bị thiếu.", details={"title": "Bắt buộc."})
    assert error.message_vi == "Tiêu đề bị thiếu."
    assert error.details == {"title": "Bắt buộc."}
    assert error.code == "VALIDATION_ERROR"


def test_details_are_copied() -> None:
    source = {"title": "Bắt buộc."}
    error = errors.ValidationError(details=source)
    source["title"] = "changed"
    source["extra"] = "x"
    assert error.details == {"title": "Bắt buộc."}


def test_subclasses_do_not_let_callers_override_code_or_status() -> None:
    with pytest.raises(TypeError):
        errors.NotFoundError(code="X")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        errors.NotFoundError(status=200)  # type: ignore[call-arg]


def test_can_be_raised_and_caught_as_app_error() -> None:
    with pytest.raises(AppError) as caught:
        raise errors.TaskClosedError()
    assert caught.value.status == 409
