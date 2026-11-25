"""Integration test settings. The fixtures moved to tests/conftest.py (shared by every test folder).

Owner: M1 (fixtures written for T1.5; moved by M3 on 25/11/2026 as this file allowed). The
constants stay importable from here for the tests that use them.
"""

from tests.conftest import DEFAULT_PASSWORD, SECRET_KEY, TOKEN_RE  # noqa: F401
