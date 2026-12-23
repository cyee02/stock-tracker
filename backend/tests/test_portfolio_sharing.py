"""Settings → Privacy: tailnet users see the portfolio only once the owner allows them."""

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.routes.portfolio import mask_account
from test_portfolio import PROFILES, FakeGateway, snapshot

OWNER = {"Tailscale-User-Login": "me@example.com", "Tailscale-User-Name": "Me"}
GUEST = {"Tailscale-User-Login": "Friend@Example.com", "Tailscale-User-Name": "Friend"}


def build(tmp_path, allowed=("me@example.com",), peer=("127.0.0.1", 41234), db="t.db"):
    settings = Settings(
        admin_key="", db_path=str(tmp_path / db), cache_ttl_seconds=60, static_dir="/nonexistent",
        tailscale_auth=True, tailscale_allowed_logins=allowed,
    )
    app = create_app(settings, gateway=FakeGateway(snapshot()), fund_profile_loader=PROFILES.get)
    return TestClient(app, client=peer)


@pytest.fixture
def client(tmp_path):
    return build(tmp_path)


def privacy(client):
    return client.get("/api/settings/privacy", headers=OWNER).json()


def test_guest_is_kept_out_until_allowed_and_shows_up_as_seen(client):
    assert client.get("/api/me", headers=GUEST).status_code == 401
    assert client.get("/api/portfolio", headers=GUEST).status_code == 401
    seen = privacy(client)["seen"]
    assert [u["login"] for u in seen] == ["friend@example.com"]  # the owner isn't offered


def test_allowed_guest_sees_portfolio_read_only(client):
    r = client.post("/api/settings/privacy/portfolio-viewers", json={"login": " Friend@Example.com "}, headers=OWNER)
    assert r.status_code == 200
    body = r.json()
    assert [v["login"] for v in body["portfolio_viewers"]] == ["friend@example.com"]
    assert body["seen"] == []

    assert client.get("/api/me", headers=GUEST).json() == {"role": "viewer", "name": "Friend", "portfolio": True}
    p = client.get("/api/portfolio", headers=GUEST).json()
    assert p["can_edit"] is False and p["account"] == "•••"  # "U1", masked
    assert "accounts" not in p["gateway"] and "host" not in p["gateway"]
    assert client.get("/api/portfolio/status", headers=GUEST).status_code == 200

    # Read-only: no edits, no settings, no watchlist changes.
    override = {"symbol": "VOO", "asset_class": "Bonds"}
    assert client.put("/api/portfolio/overrides/1", json=override, headers=GUEST).status_code == 403
    assert client.get("/api/settings/privacy", headers=GUEST).status_code == 403
    assert client.post("/api/settings/privacy/portfolio-viewers", json={"login": "x@y.z"}, headers=GUEST).status_code == 403
    assert client.put("/api/watchlist/AAPL", headers=GUEST).status_code == 403


def test_owner_sees_full_account_and_can_edit(client):
    p = client.get("/api/portfolio", headers=OWNER).json()
    assert p["can_edit"] is True and p["account"] == "U1"


def test_removing_a_guest_takes_effect_at_once(client):
    client.post("/api/settings/privacy/portfolio-viewers", json={"login": "friend@example.com"}, headers=OWNER)
    assert client.get("/api/portfolio", headers=GUEST).status_code == 200
    r = client.delete("/api/settings/privacy/portfolio-viewers/friend@example.com", headers=OWNER)
    assert r.status_code == 200 and r.json()["portfolio_viewers"] == []
    assert client.get("/api/portfolio", headers=GUEST).status_code == 401
    assert client.delete("/api/settings/privacy/portfolio-viewers/friend@example.com", headers=OWNER).status_code == 404


def test_rejects_owner_and_junk_logins(client):
    add = lambda login: client.post("/api/settings/privacy/portfolio-viewers", json={"login": login}, headers=OWNER)  # noqa: E731
    assert add("me@example.com").status_code == 422
    assert add("not a login").status_code == 422
    assert add("nobody").status_code == 422


def test_allowed_guest_headers_still_need_the_serve_proxy(tmp_path):
    """Being on the list doesn't let a caller off the loopback path assert that login."""
    build(tmp_path).post("/api/settings/privacy/portfolio-viewers", json={"login": "friend@example.com"}, headers=OWNER)
    off_box = build(tmp_path, peer=("100.64.0.9", 1234))
    assert off_box.get("/api/portfolio", headers=GUEST).status_code == 401
    funnel = build(tmp_path)
    assert funnel.get("/api/portfolio", headers={**GUEST, "Tailscale-Funnel-Request": "true"}).status_code == 401


def test_share_link_viewers_never_see_the_portfolio(client):
    _, token = client.app.state.db.create_link("Alice")
    assert client.get("/api/portfolio", headers={"Authorization": f"Bearer {token}"}).status_code == 403


def test_open_tailnet_is_flagged(tmp_path):
    """With no TAILSCALE_ALLOWED_LOGINS every tailnet user is treated as the owner; Settings says so."""
    open_client = build(tmp_path, allowed=())
    body = open_client.get("/api/settings/privacy", headers=GUEST).json()
    assert body["open_to_tailnet"] is True
    assert privacy(build(tmp_path, db="other.db"))["open_to_tailnet"] is False


def test_mask_account():
    assert mask_account("U1234567") == "U•••••67"
    assert mask_account("U1") == "•••"
