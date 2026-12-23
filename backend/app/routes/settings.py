"""Owner settings. Privacy: which tailnet users may see the portfolio."""

import re

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.auth import require_admin

router = APIRouter(prefix="/api/settings", dependencies=[Depends(require_admin)])

# Tailscale logins look like "name@example.com" or "name@github".
LOGIN_RE = re.compile(r"^[^\s@]+@[^\s@]+$")


def _clean_login(login: str) -> str:
    v = login.strip().lower()
    if not LOGIN_RE.match(v) or len(v) > 254:
        raise HTTPException(422, f"Not a Tailscale login: {login!r}. It looks like name@example.com")
    return v


def _privacy(request: Request) -> dict:
    settings = request.app.state.settings
    db = request.app.state.db
    owners = list(settings.tailscale_allowed_logins)
    viewers = db.list_portfolio_viewers()
    allowed = {v["login"] for v in viewers}
    return {
        "tailscale_auth": settings.tailscale_auth,
        # Logins treated as you. Empty under TAILSCALE_AUTH means every tailnet
        # user is treated as you, so the list below can't keep anyone out.
        "owner_logins": owners,
        "open_to_tailnet": settings.tailscale_auth and not owners,
        "portfolio_viewers": viewers,
        # Others who opened the app recently and could be allowed.
        "seen": [u for u in db.list_tailnet_users() if u["login"] not in allowed and u["login"] not in owners],
    }


@router.get("/privacy")
def privacy(request: Request):
    return _privacy(request)


class NewViewer(BaseModel):
    login: str = Field(..., min_length=3, max_length=254)


@router.post("/privacy/portfolio-viewers")
def allow(request: Request, body: NewViewer):
    login = _clean_login(body.login)
    if login in request.app.state.settings.tailscale_allowed_logins:
        raise HTTPException(422, f"{login} is already you (in TAILSCALE_ALLOWED_LOGINS) and sees everything")
    request.app.state.db.add_portfolio_viewer(login)
    return _privacy(request)


@router.delete("/privacy/portfolio-viewers/{login}")
def disallow(request: Request, login: str):
    if not request.app.state.db.remove_portfolio_viewer(login.strip().lower()):
        raise HTTPException(404, f"{login} wasn't allowed")
    return _privacy(request)
