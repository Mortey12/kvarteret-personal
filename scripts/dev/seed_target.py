"""The safety checks every dev seed script runs before it writes.

Two independent checks, because neither is enough alone:

1. **Where.** A script seeds a database on this machine (``localhost`` / ``127.0.0.1``). Any other
   database is seeded only on purpose: ``DEV_SEED_CONFIRM`` must equal the whole target, written
   ``user@host:port/database`` (no password). The host name alone is not enough: a hosted pooler
   host is shared by many projects, and the user name is what tells them apart.
2. **What is already there.** Whatever the URL says, seeding is refused when the database holds a
   volunteer or a user account that could be a real person: an email that does not end in
   ``@example.dev`` (the dev admin account is allowed). A tunnel on ``localhost`` that leads to a
   real database passes the first check, and stops here.

Nothing is written when a check fails.
"""

from __future__ import annotations

import os

from sqlalchemy import func, or_, select
from sqlalchemy.engine import make_url

from app.db.tables import user_accounts, volunteer_records

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
CONFIRM_ENV = "DEV_SEED_CONFIRM"
FAKE_DOMAIN = "@example.dev"
DEV_ADMIN_DEFAULT = "dev@kvarteret.dev"


class SeedRefused(RuntimeError):
    """A safety check failed; nothing was written."""


def target_fingerprint(database_url: str) -> str:
    """``user@host:port/database`` of a URL, without the password."""
    url = make_url(database_url)
    port = f":{url.port}" if url.port else ""
    return f"{url.username or ''}@{url.host or ''}{port}/{url.database or ''}"


def check_database_target(database_url: str, confirm: str | None) -> None:
    """Refuses a database that is not on this machine, unless confirmed with the whole target."""
    host = make_url(database_url).host
    if not host:
        raise SeedRefused("The database URL has no host name, so it cannot be checked.")
    if host in LOCAL_HOSTS:
        return
    expected = target_fingerprint(database_url)
    if confirm != expected:
        raise SeedRefused(
            f"{host} is not on this machine. To seed it on purpose, set {CONFIRM_ENV}={expected}."
        )


async def ensure_only_fake_people(session) -> None:
    """Refuses when the database holds anyone who could be a real person."""
    volunteer_email = func.lower(volunteer_records.c.email)
    volunteers = await session.scalar(
        select(func.count())
        .select_from(volunteer_records)
        .where(
            or_(volunteer_records.c.email.is_(None), ~volunteer_email.like(f"%{FAKE_DOMAIN}"))
        )
    )
    if volunteers:
        raise SeedRefused(
            f"{volunteers} volunteer(s) have no email or one that does not end in {FAKE_DOMAIN}. "
            "Seeding only runs on fake data."
        )
    dev_admin = os.environ.get("DEV_ADMIN_EMAIL", DEV_ADMIN_DEFAULT).lower()
    user_email = func.lower(user_accounts.c.email)
    users = await session.scalar(
        select(func.count())
        .select_from(user_accounts)
        .where(user_email != dev_admin, ~user_email.like(f"%{FAKE_DOMAIN}"))
    )
    if users:
        raise SeedRefused(
            f"{users} user account(s) have an email that does not end in {FAKE_DOMAIN} "
            "(the dev admin is allowed). Seeding only runs on fake data."
        )
