"""Entry point from Personal to the Skiftlista leader page on the website.

The website reads the shared Personal session cookie and asks the leader API
(``/api/v1/shifts``) what the viewer may plan, so this route only makes sure
the viewer is logged in before sending them there. It is also where the login
page sends a leader back to, after "Logg inn med Kvarteret Personal".
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from fastapi.responses import RedirectResponse

from app.dependencies import get_current_user, get_settings

router = APIRouter()


@router.get("/skiftlista")
async def skiftlista(
    current_user=Depends(get_current_user),
    settings=Depends(get_settings),
):
    if current_user is None:
        return RedirectResponse(
            url="/login?next=/skiftlista", status_code=status.HTTP_303_SEE_OTHER
        )
    website = settings.website_base_url.rstrip("/")
    # No language in the path: the website opens it in the leader's chosen language.
    return RedirectResponse(
        url=f"{website}/skiftlista", status_code=status.HTTP_303_SEE_OTHER
    )
