"""Tests for app/llm/_sdk.py: the SDK's compile-time SyntaxWarning is silenced, nothing else is.

Owner: M1 | Status: implemented (T1.6, CI fix)
"""

import warnings

import pytest

from app.llm import _sdk

BAD_ESCAPE = 'text = "invalid \\/ escape"\n'  # compiles with a SyntaxWarning
SDK_FILES = [
    "/home/runner/work/repo/.venv/lib/python3.12/site-packages/google/genai/types.py",
    r"D:\proj\.venv\Lib\site-packages\google\genai\types.py",
]


def count_warnings(filename: str, *, filtered: bool) -> int:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        if filtered:
            warnings.filterwarnings(
                "ignore", category=SyntaxWarning, module=_sdk.SDK_WARNING_MODULE
            )
        compile(BAD_ESCAPE, filename, "exec")
    return len(caught)


@pytest.mark.parametrize("filename", SDK_FILES)
def test_the_sdk_file_would_warn_without_the_filter(filename: str) -> None:
    assert count_warnings(filename, filtered=False) == 1


@pytest.mark.parametrize("filename", SDK_FILES)
def test_the_filter_silences_the_sdk_file_on_every_os(filename: str) -> None:
    assert count_warnings(filename, filtered=True) == 0


@pytest.mark.parametrize(
    "filename",
    ["/repo/app/llm/gateway.py", "/x/site-packages/google/genai/errors.py", "/x/other/types.py"],
)
def test_other_files_still_warn(filename: str) -> None:
    assert count_warnings(filename, filtered=True) == 1


def test_the_sdk_names_are_the_real_modules() -> None:
    assert _sdk.genai.__name__ == "google.genai"
    assert _sdk.genai_errors.__name__ == "google.genai.errors"
    assert _sdk.genai_types.__name__ == "google.genai.types"
    assert issubclass(_sdk.genai_errors.ClientError, _sdk.genai_errors.APIError)
