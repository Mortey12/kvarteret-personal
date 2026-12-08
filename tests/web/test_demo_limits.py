"""What testers may not change in the hosted demo (app/web/demo_limits.py)."""

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.dependencies import get_current_user
from app.main import create_app
from app.runtime import build_application_container
from app.web.demo_limits import (
    ACCESS_MESSAGE,
    DELETE_MESSAGE,
    EMAIL_MESSAGE,
    refusal,
)
from tests.support.helpers import csrf_headers, prime_csrf


@pytest.mark.parametrize(
    ("method", "path", "values", "expected"),
    [
        ("DELETE", "/groups/3", [], DELETE_MESSAGE),
        ("POST", "/groups/3/archive", [], DELETE_MESSAGE),
        ("PATCH", "/volunteers/4", ["Kari", "kari.nordmann@uib.no"], EMAIL_MESSAGE),
        ("POST", "/admin-accounts", ["kari.nordmann@example.dev"], ACCESS_MESSAGE),
        ("POST", "/admin-accounts/from-volunteer", ["4", "Viewer"], ACCESS_MESSAGE),
        ("PATCH", "/admin-accounts/5", ["Viewer"], ACCESS_MESSAGE),
        ("POST", "/admin-accounts/5/onboarding", [], ACCESS_MESSAGE),
        ("POST", "/admin-accounts/5/impersonate", [], None),
        ("GET", "/admin-accounts", [], None),
        ("POST", "/groups/3/roles", ["Barista"], None),
        ("GET", "/groups/3", [], None),
    ],
)
def test_deletes_access_changes_and_real_emails_are_refused(
    method, path, values, expected
):
    assert refusal(method, path, values) == expected


def _client(*, enabled: bool) -> TestClient:
    settings = (
        Settings(
            demo_login_enabled=True,
            demo_access_code="demo-kode-1234",
            demo_app_code="493021",
        )
        if enabled
        else Settings()
    )
    app = create_app(build_application_container(settings))
    app.dependency_overrides[get_current_user] = lambda: None
    client = TestClient(app)
    prime_csrf(client, path="/login")
    return client


def test_a_delete_from_htmx_gets_a_message_in_the_demo():
    client = _client(enabled=True)
    response = client.delete(
        "/groups/3", headers={**csrf_headers(client), "HX-Request": "true"}
    )
    assert response.status_code == 403
    assert response.json() == {"detail": DELETE_MESSAGE}


def test_a_form_with_a_real_email_gets_a_page_in_the_demo():
    client = _client(enabled=True)
    response = client.post(
        "/login/app/code",
        data={"email": "kari@gmail.com"},
        headers=csrf_headers(client),
    )
    assert response.status_code == 403
    assert "@example.dev" in response.text
    assert "kari@gmail.com" not in response.text


def test_nothing_is_refused_outside_the_demo():
    client = _client(enabled=False)
    response = client.delete(
        "/groups/3", headers={**csrf_headers(client), "HX-Request": "true"}
    )
    assert response.status_code != 403 or response.json() != {"detail": DELETE_MESSAGE}


def test_links_point_at_the_demo_site_that_forwards_the_page():
    client = _client(enabled=True)
    page = client.get(
        "/login", headers={"X-Forwarded-Host": "skiftlista-demo.vercel.app"}
    )
    assert "http://skiftlista-demo.vercel.app/static/" in page.text
    assert "testserver/static/" not in page.text
