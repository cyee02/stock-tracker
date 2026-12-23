"""The owner's IBKR portfolio: holdings by weight and asset class. Owner only:
share-link viewers never see it."""

from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.auth import require_admin
from app.ibkr import IBUnavailable
from app.portfolio import ASSET_CLASSES, TAGS, build_portfolio, is_fund, yahoo_symbol

router = APIRouter(prefix="/api/portfolio", dependencies=[Depends(require_admin)])


def _gateway(request: Request):
    gw = request.app.state.gateway
    if gw is None:
        raise HTTPException(503, "IB Gateway isn't set up: set IB_HOST (see deploy/zshrc.example)")
    return gw


def _profiles(request: Request, holdings) -> dict:
    """Yahoo fund data for holdings that need it: funds, and anything IBKR had no details for."""
    cache = request.app.state.fund_profiles
    wanted = {}
    for h in holdings:
        symbol = yahoo_symbol(h)
        if symbol and (is_fund(h, None) or not h.stock_type):
            wanted[h.con_id] = symbol
    with ThreadPoolExecutor(max_workers=8) as pool:
        found = dict(zip(wanted, pool.map(cache.get, wanted.values())))
    return found


@router.get("")
def portfolio(request: Request):
    gw = _gateway(request)
    try:
        snap = gw.snapshot()
    except IBUnavailable as exc:
        raise HTTPException(503, f"Can't reach IBKR: {exc}")
    profiles = _profiles(request, snap.holdings)
    body = build_portfolio(snap, profiles, request.app.state.db.portfolio_overrides())
    return {**body, "gateway": gw.status()}


@router.get("/status")
def status(request: Request):
    """How the IB Gateway connection is doing, for checking it stays up."""
    gw = request.app.state.gateway
    return gw.status() if gw is not None else {"configured": False, "connected": False}


class Override(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=40)
    # None keeps the automatic value. For the tag, "" means "no tag".
    asset_class: str | None = None
    tag: str | None = None


@router.put("/overrides/{con_id}")
def set_override(request: Request, con_id: int, body: Override):
    if body.asset_class is not None and body.asset_class not in ASSET_CLASSES:
        raise HTTPException(422, f"asset_class must be one of {', '.join(ASSET_CLASSES)}")
    if body.tag not in (None, "") and body.tag not in TAGS:
        raise HTTPException(422, f"tag must be one of {', '.join(TAGS)}, or empty for none")
    request.app.state.db.set_portfolio_override(con_id, body.symbol, body.asset_class, body.tag)
    return {"ok": True}


@router.delete("/overrides/{con_id}", status_code=204)
def clear_override(request: Request, con_id: int):
    request.app.state.db.set_portfolio_override(con_id, "", None, None)
