from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "dev"))

from seed_target import SeedRefused, check_database_target, target_fingerprint  # noqa: E402

LOCAL = "postgresql+asyncpg://postgres:postgres@localhost:55432/kvarteret_personal_dev"
HOSTED = "postgresql+asyncpg://postgres.abcdef:secret@aws-0-eu-north-1.pooler.example.com:6543/postgres"


def test_a_database_on_this_machine_is_allowed() -> None:
    check_database_target(LOCAL, None)
    check_database_target(LOCAL.replace("localhost", "127.0.0.1"), None)


def test_any_other_database_is_refused_unless_the_whole_target_is_confirmed() -> None:
    with pytest.raises(SeedRefused) as refused:
        check_database_target(HOSTED, None)
    assert "secret" not in str(refused.value)

    # The host alone is not enough; a shared pooler host serves many projects.
    with pytest.raises(SeedRefused):
        check_database_target(HOSTED, "aws-0-eu-north-1.pooler.example.com")

    check_database_target(HOSTED, target_fingerprint(HOSTED))


def test_the_fingerprint_leaves_out_the_password() -> None:
    assert target_fingerprint(HOSTED) == (
        "postgres.abcdef@aws-0-eu-north-1.pooler.example.com:6543/postgres"
    )


def test_a_url_without_a_host_is_refused() -> None:
    with pytest.raises(SeedRefused):
        check_database_target("postgresql+asyncpg:///kvarteret", None)
