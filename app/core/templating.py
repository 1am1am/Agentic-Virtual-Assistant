"""The one shared Jinja2 environment: templates directory, autoescape, CSRF token in every context.

Owner: M1 | Layer: L0 | Status: implemented (T1.5 chunk B)
Shared platform code (owner M1). Every module's ``web.py`` renders through ``templates``.
Contract: docs/modules/Frontend_and_User_Interface.md §5 (autoescape, no ``|safe`` on user text)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Lives in ``app/core`` (not ``app/web``) because ``app/core`` must not import upward. Template
filters (``vn_datetime``, ``field_label``, ...) are registered on ``templates.env`` by ``app/main.py``
once T1.7 delivers ``app/web/filters.py``.

Every template gets ``csrf_token`` (the session's token, or ``""`` when there is no valid session)
and ``csrf_field_name``. In a form: ``<input type="hidden" name="{{ csrf_field_name }}" value="{{ csrf_token }}">``.
For HTMX, ``base.html`` (T1.7) puts the header on ``<body>``:
``<body hx-headers='{{ {"X-CSRF-Token": csrf_token}|tojson }}'>``.
"""

from pathlib import Path

from starlette.requests import Request
from starlette.templating import Jinja2Templates

from app.core.deps import get_app_settings
from app.core.security import CSRF_FIELD_NAME, csrf_token, read_session

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "web" / "templates"


def csrf_context(request: Request) -> dict[str, str]:
    """Template context processor: ``csrf_token`` and ``csrf_field_name``.

    Uses ``request.state.session`` when a route or ``require_user`` already set it (a session that
    was issued during THIS request is not in the cookie yet), else decodes the cookie. A broken
    configuration (no SECRET_KEY) gives an empty token instead of crashing, because this also runs
    while an error page is rendered.
    """
    session = getattr(request.state, "session", None)
    if session is None:
        try:
            session = read_session(request, get_app_settings(request))
        except RuntimeError:
            session = None
    return {
        "csrf_token": csrf_token(session) if session is not None else "",
        "csrf_field_name": CSRF_FIELD_NAME,
    }


templates = Jinja2Templates(directory=TEMPLATES_DIR, context_processors=[csrf_context])
