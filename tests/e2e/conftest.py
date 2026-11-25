"""Fixtures of the E2E tests: the integration fixtures (real PostgreSQL per test, real app, logins).

Owner: M3 | Layer: edge (tests)
The database, app and client fixtures are M1's (tests/integration/conftest.py, T1.5); they are
re-exported here so the E2E script runs on the same throwaway database and the real create_app().
"""

from tests.integration.conftest import (  # noqa: F401
    app,
    app_settings,
    csrf_for,
    integration_engine,
    integration_server,
    login_as,
    make_client,
    make_user,
    session_factory,
)
