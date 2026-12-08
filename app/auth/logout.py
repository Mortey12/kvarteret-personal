"""Ending a web session: the form in Personal's top bar and the leader page's top bar."""

from __future__ import annotations

from fastapi import Request
from itsdangerous import BadSignature

from app.auth.cookies import SessionCookieSigner
from app.auth.models import AuthenticatedUser
from app.auth.roles import UserRole
from app.observability import get_logger, log_admin_activity

logger = get_logger(__name__)


async def end_session(
    request: Request,
    current_user: AuthenticatedUser | None,
    session_cookie_signer: SessionCookieSigner,
    session_cookie_name: str,
    session_store,
) -> None:
    """Revokes the session in the cookie, so the cookie stops working wherever it is kept."""
    signed_cookie = request.cookies.get(session_cookie_name)
    if signed_cookie:
        try:
            session_id = session_cookie_signer.unsign_session_id(signed_cookie)
            await session_store.delete_session(session_id)
        except BadSignature:
            logger.warning("auth.logout.invalid_cookie_discarded", extra={"event": "auth.logout.invalid_cookie_discarded"})
        except Exception:
            logger.exception("auth.logout.revocation_failed", extra={"event": "auth.logout.revocation_failed"})
    if current_user is not None and current_user.role == UserRole.ADMIN:
        log_admin_activity(
            request=request,
            user=current_user,
            action="logout",
            subject_type="session",
            subject_id=getattr(
                getattr(request.state, "session", None), "session_id", None
            ),
        )
