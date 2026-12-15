"""RetryTransientDBErrorsMiddleware tests.

Render sleeps when idle and the Supabase pooler drops idle connections, so
the first request that touches a dead connection fails with an
``OperationalError`` — a 500 that a reload used to fix. The middleware must
re-run *safe* (read-only) requests exactly once with a fresh connection and
leave everything else alone.
"""

import pytest
from django.db.utils import OperationalError
from django.urls import reverse

import chat.views as chat_views

pytestmark = pytest.mark.integration


def _flaky(monkeypatch, failures):
    """Make the inbox builder raise OperationalError for the first N calls."""
    real = chat_views._build_home_inbox_context
    state = {"calls": 0}

    def flaky(request):
        state["calls"] += 1
        if state["calls"] <= failures:
            raise OperationalError("server closed the connection unexpectedly")
        return real(request)

    monkeypatch.setattr(chat_views, "_build_home_inbox_context", flaky)
    return state


def test_get_retries_once_after_transient_db_error(auth_client, monkeypatch):
    # The test client re-raises signaled exceptions by default; here the
    # retry turns the failure into a 200, but attempt 1 still signalled.
    auth_client.raise_request_exception = False
    state = _flaky(monkeypatch, failures=1)

    resp = auth_client.get(reverse("chat:home-view"))

    assert resp.status_code == 200
    assert state["calls"] == 2  # failed once, retried once, then served


def test_get_gives_up_after_single_retry(auth_client, monkeypatch):
    auth_client.raise_request_exception = False
    state = _flaky(monkeypatch, failures=99)

    resp = auth_client.get(reverse("chat:home-view"))

    assert resp.status_code == 500
    assert state["calls"] == 2  # exactly one retry, then stop


def test_post_is_never_retried(auth_client, monkeypatch):
    """Replaying a POST could repeat side effects — no retry."""
    auth_client.raise_request_exception = False
    state = _flaky(monkeypatch, failures=99)

    resp = auth_client.post(reverse("chat:home-view"), {})

    assert resp.status_code == 500
    assert state["calls"] == 1


def test_non_db_errors_are_not_retried(auth_client, monkeypatch):
    """A genuine bug in the view must surface, not get papered over."""
    auth_client.raise_request_exception = False
    state = {"calls": 0}

    def boom(request):
        state["calls"] += 1
        raise ValueError("bug in the view")

    monkeypatch.setattr(chat_views, "_build_home_inbox_context", boom)

    resp = auth_client.get(reverse("chat:home-view"))

    assert resp.status_code == 500
    assert state["calls"] == 1
