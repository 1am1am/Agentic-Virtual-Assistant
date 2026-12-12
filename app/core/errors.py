"""AppError hierarchy (docs/03 §9; one class per code in IO rules §8.1). Error handlers come with T1.5/T1.7.

Owner: M1 | Layer: L0 | Status: implemented (T1.4: hierarchy; contracts 1.3.1 adds NoticeTargetNotFoundError)
Shared platform code (owner M1). Any module may import it.
Contract: docs/handoff/Module_IO_Rules.md §8; docs/03 §9
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Rules (IO-53, IO-56): raise only the classes below; do not invent codes (ask for a contract
change). ``message_vi`` says what happened and what to do next; ``details`` never holds stack
traces, tokens or another user's data. Note: ``ValidationError`` here is NOT pydantic's; when a
module needs both, import pydantic's as ``from pydantic import ValidationError as PydanticError``.
"""

from typing import ClassVar


class AppError(Exception):
    """Base error and the ``INTERNAL`` (500) error: ``AppError(code, message_vi, status, details)``.

    Every argument is optional; omitted ones fall back to the class defaults, so
    ``AppError()`` is the generic internal error. Concrete subclasses fix ``code`` and
    ``status`` and accept ``(message_vi=None, *, details=None)``.

    >>> err = AppError()
    >>> (err.code, err.status)
    ('INTERNAL', 500)
    >>> AppError("X", "Lỗi", 418, {"a": "b"}).details
    {'a': 'b'}
    """

    CODE: ClassVar[str] = "INTERNAL"
    STATUS: ClassVar[int] = 500
    DEFAULT_MESSAGE_VI: ClassVar[str] = "Đã xảy ra lỗi không mong muốn. Vui lòng thử lại sau."

    def __init__(
        self,
        code: str | None = None,
        message_vi: str | None = None,
        status: int | None = None,
        details: dict[str, str] | None = None,
    ) -> None:
        self.code: str = code if code is not None else self.CODE
        self.message_vi: str = message_vi if message_vi is not None else self.DEFAULT_MESSAGE_VI
        self.status: int = status if status is not None else self.STATUS
        # Copy so a caller mutating its dict later cannot change the error.
        self.details: dict[str, str] | None = dict(details) if details is not None else None
        super().__init__(self.message_vi)

    def __str__(self) -> str:
        return self.message_vi


class _CodedError(AppError):
    """Base of the concrete errors: code and status come from the class, not the caller."""

    def __init__(
        self, message_vi: str | None = None, *, details: dict[str, str] | None = None
    ) -> None:
        super().__init__(self.CODE, message_vi, self.STATUS, details)


class ValidationError(_CodedError):
    """Bad input; ``details`` keys are field names (``ActivityField`` values for activity forms)."""

    CODE = "VALIDATION_ERROR"
    STATUS = 422
    DEFAULT_MESSAGE_VI = (
        "Dữ liệu không hợp lệ. Vui lòng kiểm tra các trường được đánh dấu và thử lại."
    )


class NotFoundError(_CodedError):
    """Missing, or not visible to the caller (IO-54: someone else's pending activity, task, ...)."""

    CODE = "NOT_FOUND"
    STATUS = 404
    DEFAULT_MESSAGE_VI = "Không tìm thấy nội dung bạn yêu cầu."


class UnauthenticatedError(_CodedError):
    """Login required."""

    CODE = "UNAUTHENTICATED"
    STATUS = 401
    DEFAULT_MESSAGE_VI = "Bạn cần đăng nhập để tiếp tục."


class InvalidTransitionError(_CodedError):
    """Participation state machine violation (M8 tracker)."""

    CODE = "INVALID_TRANSITION"
    STATUS = 409
    DEFAULT_MESSAGE_VI = (
        "Không thể chuyển sang trạng thái này từ trạng thái hiện tại. Vui lòng tải lại trang."
    )


class InvalidStateError(_CodedError):
    """Catalog action on an activity in the wrong state (M6), e.g. publishing a non-pending one."""

    CODE = "INVALID_STATE"
    STATUS = 409
    DEFAULT_MESSAGE_VI = "Thao tác này không áp dụng được cho hoạt động ở trạng thái hiện tại."


class NoticeTargetNotFoundError(_CodedError):
    """A cancel/postpone notice names no activity in the catalog (M6 raises, M9 catches).

    A business outcome, not a system failure: M9 catches it outside the SAVEPOINT and records
    ``PipelineOutcome(kind=notice_target_not_found, activity_id=None)``; the catalog is unchanged.
    """

    CODE = "NOTICE_TARGET_NOT_FOUND"
    STATUS = 422
    DEFAULT_MESSAGE_VI = (
        "Không tìm thấy hoạt động mà thông báo hủy/hoãn này nhắc tới. "
        "Danh mục hoạt động được giữ nguyên."
    )


class TaskClosedError(_CodedError):
    """Verification task already answered or expired (M9)."""

    CODE = "TASK_CLOSED"
    STATUS = 409
    DEFAULT_MESSAGE_VI = "Nhiệm vụ xác minh này đã được trả lời hoặc đã hết hạn."


class NotSubmitterError(_CodedError):
    """Visible object, but the action is reserved to its submitter (IO-54)."""

    CODE = "NOT_SUBMITTER"
    STATUS = 403
    DEFAULT_MESSAGE_VI = "Chỉ người đăng hoạt động này mới thực hiện được thao tác này."


class DuplicateFeedbackError(_CodedError):
    """The same report was sent twice (M9)."""

    CODE = "DUPLICATE_FEEDBACK"
    STATUS = 409
    DEFAULT_MESSAGE_VI = "Bạn đã gửi phản hồi này rồi."


class UnsupportedSourceError(_CodedError):
    """URL submission from a source that is not supported (M9)."""

    CODE = "UNSUPPORTED_SOURCE"
    STATUS = 422
    DEFAULT_MESSAGE_VI = "Nguồn này chưa được hỗ trợ. Hãy dán trực tiếp nội dung thông báo."


class FetchFailedError(_CodedError):
    """The page could not be downloaded (M9)."""

    CODE = "FETCH_FAILED"
    STATUS = 422
    DEFAULT_MESSAGE_VI = (
        "Không tải được trang này. Hãy kiểm tra đường dẫn hoặc dán trực tiếp nội dung thông báo."
    )


class BlockedUrlError(_CodedError):
    """The URL is not allowed to be fetched (M9, SSRF protection)."""

    CODE = "BLOCKED_URL"
    STATUS = 422
    DEFAULT_MESSAGE_VI = (
        "Đường dẫn này không được phép truy cập. Hãy dán trực tiếp nội dung thông báo."
    )


class TextTooShortError(_CodedError):
    """Submitted text is shorter than the minimum (M9)."""

    CODE = "TEXT_TOO_SHORT"
    STATUS = 422
    DEFAULT_MESSAGE_VI = "Nội dung quá ngắn. Hãy dán đầy đủ thông báo hoạt động."


class TextTooLongError(_CodedError):
    """Submitted text is longer than the maximum (M9)."""

    CODE = "TEXT_TOO_LONG"
    STATUS = 422
    DEFAULT_MESSAGE_VI = "Nội dung quá dài. Hãy rút gọn hoặc tách thành nhiều thông báo."


class LLMUnavailableError(_CodedError):
    """Gemini unreachable or rate limited after retries (M1 gateway)."""

    CODE = "LLM_UNAVAILABLE"
    STATUS = 503
    DEFAULT_MESSAGE_VI = "Dịch vụ AI tạm thời không khả dụng. Vui lòng thử lại sau ít phút."


class LLMOutputInvalidError(_CodedError):
    """Gemini output failed validation after one corrective retry (M1 gateway)."""

    CODE = "LLM_INVALID_OUTPUT"
    STATUS = 502
    DEFAULT_MESSAGE_VI = (
        "AI trả về kết quả không hợp lệ. Vui lòng thử lại hoặc nhập thông tin thủ công."
    )


class CalendarNotConfiguredError(_CodedError):
    """Google OAuth client (or the token encryption key) is not configured (M7, core.crypto)."""

    CODE = "CALENDAR_NOT_CONFIGURED"
    STATUS = 503
    DEFAULT_MESSAGE_VI = (
        "Tạm thời chưa thể kết nối Google Calendar. Bạn có thể nhập lịch học trong Hồ sơ."
    )


class CalendarAuthExpiredError(_CodedError):
    """Google token invalid or expired: the user must reconnect (M7)."""

    CODE = "CALENDAR_AUTH_EXPIRED"
    STATUS = 409
    DEFAULT_MESSAGE_VI = "Kết nối Google Calendar đã hết hạn. Vui lòng kết nối lại."


class CalendarUnavailableError(_CodedError):
    """Google API error after retries (M7)."""

    CODE = "CALENDAR_UNAVAILABLE"
    STATUS = 503
    DEFAULT_MESSAGE_VI = "Không kết nối được Google Calendar lúc này. Vui lòng thử lại sau."


class RateLimitedError(_CodedError):
    """Too many login attempts (M1)."""

    CODE = "RATE_LIMITED"
    STATUS = 429
    DEFAULT_MESSAGE_VI = "Bạn thử quá nhiều lần. Vui lòng đợi một lúc rồi thử lại."
