"""Request-level resilience against transient database errors."""

import logging

from django.db import connections
from django.db.utils import InterfaceError, OperationalError

logger = logging.getLogger(__name__)

# Only re-run read-only requests; replaying a POST could repeat side effects.
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


class RetryTransientDBErrorsMiddleware:
    """Re-run a safe request once after a transient database error.

    Render sleeps when idle and the Supabase pooler drops idle connections;
    the first request that touches a dead connection fails with
    ``OperationalError`` and the user sees a 500 that disappears on reload.
    For safe (read-only) methods this middleware drops the dead connection
    and re-runs the request once instead of failing.

    ``process_exception`` only *records* the error — Django hands us the
    exception directly, which is reliable in both sync and async stacks —
    while the actual retry happens in ``__call__`` once the 500 response
    bubbles up, so the re-run happens in exactly the context the original
    call ran in. At most one retry per request.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if (
            response.status_code >= 500
            and request.method in SAFE_METHODS
            and getattr(request, "_transient_db_error", False)
            and getattr(request, "_db_retries", 0) < 1
        ):
            request._db_retries = getattr(request, "_db_retries", 0) + 1
            request._transient_db_error = False
            logger.warning(
                "Transient database error on %s %s; retrying once",
                request.method,
                request.path,
            )
            # Drop the dead connection(s) so the retry opens a fresh one.
            # Never close mid-transaction: Django would flag the connection
            # needs_rollback and refuse to reopen it, poisoning the retry
            # (tests always run inside a transaction; production doesn't).
            for conn in connections.all(initialized_only=True):
                if conn.in_atomic_block:
                    continue
                try:
                    conn.close()
                except Exception:
                    pass
            response = self.get_response(request)
        return response

    def process_exception(self, request, exception):
        if isinstance(exception, (OperationalError, InterfaceError)):
            request._transient_db_error = True
        return None
