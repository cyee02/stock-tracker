import asyncio
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from ib_async import AccountValue, Contract, ContractDetails, PortfolioItem

from app.config import Settings
from app.ibkr import AccountSnapshot, Holding, IBGateway, IBUnavailable, account_values
from app.main import create_app
from app.portfolio import FundProfile, build_portfolio, classify, yahoo_symbol

ADMIN = "admin-key-for-tests-0123456789"
AUTH = {"Authorization": f"Bearer {ADMIN}"}


def stock(symbol, con_id=1, stock_type="COMMON", industry="", category="", exchange="NASDAQ", currency="USD",
          value=1000.0, name=None, sec_type="STK"):
    return Holding(
        con_id=con_id, symbol=symbol, sec_type=sec_type, currency=currency, primary_exchange=exchange,
        name=name or symbol, quantity=10, price=value / 10, market_value=value, avg_cost=90, unrealized_pnl=100,
        stock_type=stock_type, industry=industry, category=category,
    )


def etf(symbol, name, **kw):
    kw.setdefault("stock_type", "ETF")
    kw.setdefault("exchange", "ARCA")
    return stock(symbol, name=name, **kw)


# Shapes as Yahoo returned them for these funds (December 2026).
PROFILES = {
    "VOO": FundProfile("ETF", "Vanguard S&P 500 ETF", "Large Blend", None,
                       {"cashPosition": 0.004, "stockPosition": 0.996}, {"technology": 0.38, "realestate": 0.02}),
    "VNQ": FundProfile("ETF", "Vanguard Real Estate ETF", "Real Estate", None,
                       {"stockPosition": 0.99, "cashPosition": 0.01}, {"realestate": 0.99}),
    "BND": FundProfile("ETF", "Vanguard Total Bond Market ETF", "Intermediate Core Bond", None,
                       {"cashPosition": 0.01, "bondPosition": 0.99}),
    "GLD": FundProfile("ETF", "SPDR Gold Shares", "Commodities Focused", None, {"otherPosition": 1.0}),
    "MTUM": FundProfile("ETF", "iShares MSCI USA Momentum Factor ETF", "Large Blend", None,
                        {"stockPosition": 1.0}, {"technology": 0.49}),
    "AOR": FundProfile("ETF", "iShares Core 60/40 Balanced Allocation ETF", "Global Moderate Allocation", None,
                       {"cashPosition": 0.01, "stockPosition": 0.6, "bondPosition": 0.4}),
    "DBMF": FundProfile("ETF", "iMGP DBi Managed Futures Strategy ETF", "Systematic Trend", None,
                        {"cashPosition": 0.45, "stockPosition": 0.16, "bondPosition": 0.34, "otherPosition": 0.06}),
    # UCITS funds: holdings but no category.
    "IWDP.L": FundProfile("ETF", "iShares Developed Markets Property Yield UCITS ETF", None, None,
                          {"stockPosition": 0.99}, {"realestate": 0.9997}),
    "AGGU.L": FundProfile("ETF", "iShares Core Global Aggregate Bond UCITS ETF", None, None,
                          {"cashPosition": 0.01, "bondPosition": 0.99}),
    # Yahoo calls this physical-gold ETC an equity and has no holdings for it.
    "SGLN.L": FundProfile("EQUITY", "iShares Physical Gold ETC", None, None),
}


@pytest.mark.parametrize(
    "holding, profile, split, tag",
    [
        (etf("VOO", "Vanguard S&P 500 ETF"), "VOO", {"Equities": 1.0}, None),
        (etf("VNQ", "Vanguard Real Estate ETF"), "VNQ", {"Real Estate": 1.0}, None),
        (etf("BND", "Vanguard Total Bond Market ETF"), "BND", {"Bonds": 1.0}, None),
        (etf("GLD", "SPDR Gold Shares"), "GLD", {"Alternatives": 1.0}, None),
        (etf("MTUM", "ISHARES MSCI USA MOMENTUM FAC"), "MTUM", {"Equities": 1.0}, "Momentum"),
        (etf("DBMF", "iMGP DBi Managed Futures"), "DBMF", {"Alternatives": 1.0}, None),
        (etf("IWDP", "ISHARES DEV MKTS PROPERTY", exchange="LSEETF"), "IWDP.L", {"Real Estate": 1.0}, None),
        (etf("AGGU", "ISHARES CORE GLB AGG", exchange="LSEETF"), "AGGU.L", {"Bonds": 1.0}, None),
        (etf("SGLN", "ISHARES PHYSICAL GOLD ETC", exchange="LSE", stock_type="ETC"), "SGLN.L",
         {"Alternatives": 1.0}, None),
        (stock("O", industry="Real Estate", category="REITS", exchange="NYSE"), None, {"Real Estate": 1.0}, None),
        (stock("AAPL", industry="Technology", category="Computers"), None, {"Equities": 1.0}, None),
        (stock("US912828", sec_type="BOND", stock_type=""), None, {"Bonds": 1.0}, None),
        (stock("BTC", sec_type="CRYPTO", stock_type=""), None, {"Alternatives": 1.0}, None),
    ],
)
def test_classify(holding, profile, split, tag):
    c = classify(holding, PROFILES.get(profile))
    assert c.split == pytest.approx(split)
    assert c.tag == tag


def test_multi_asset_fund_follows_what_it_holds():
    c = classify(etf("AOR", "iShares Core 60/40"), PROFILES["AOR"])
    # The 1% cash is folded into the rest.
    assert c.split == pytest.approx({"Equities": 0.6 / 1.0, "Bonds": 0.4 / 1.0})
    assert c.source == "holdings"


def test_fund_without_data_is_unclassified_until_overridden():
    h = etf("XYZ", "Some Fund")
    assert classify(h, None).split == {"Unclassified": 1.0}
    c = classify(h, None, {"asset_class": "Bonds", "tag": "Value"})
    assert c.split == {"Bonds": 1.0} and c.tag == "Value" and c.source == "override"


def test_override_can_clear_the_tag_and_keep_the_class():
    c = classify(etf("MTUM", "Momentum"), PROFILES["MTUM"], {"asset_class": None, "tag": ""})
    assert c.split == {"Equities": 1.0} and c.tag is None


def test_yahoo_symbols():
    assert yahoo_symbol(stock("BRK B", exchange="NYSE")) == "BRK-B"
    assert yahoo_symbol(etf("CSPX", "x", exchange="LSEETF")) == "CSPX.L"
    assert yahoo_symbol(stock("D05", exchange="SGX")) == "D05.SI"
    assert yahoo_symbol(stock("5", exchange="SEHK")) == "0005.HK"
    assert yahoo_symbol(stock("ES", sec_type="FUT")) is None


def av(tag, value, currency):
    return AccountValue(account="U1", tag=tag, value=value, currency=currency, modelCode="")


def test_account_values():
    base, net_liq, cash, fx = account_values([
        av("NetLiquidation", "150000.5", "SGD"),
        av("TotalCashBalance", "1000", "USD"),
        av("TotalCashBalance", "0", "EUR"),
        av("TotalCashBalance", "2350", "BASE"),
        av("ExchangeRate", "1.35", "USD"),
        av("ExchangeRate", "1.00", "BASE"),
        av("AccountType", "INDIVIDUAL", ""),
    ])
    assert base == "SGD" and net_liq == 150000.5
    assert cash == {"USD": 1000.0}
    assert fx == {"USD": 1.35, "SGD": 1.0}


def snapshot(**kw):
    return AccountSnapshot(
        account="U1",
        base_currency="SGD",
        net_liquidation=4050.0,
        holdings=kw.get("holdings", [
            etf("VOO", "Vanguard S&P 500 ETF", con_id=1, value=1000),  # 1350 SGD
            etf("AOR", "iShares 60/40", con_id=2, value=1000),  # 1350 SGD
            stock("D05", con_id=3, exchange="SGX", currency="SGD", value=1350, industry="Financial"),
        ]),
        cash=kw.get("cash", {"USD": 0.0, "SGD": 0.0}),
        fx={"USD": 1.35, "SGD": 1.0},
        as_of="2026-12-18T00:00:00+00:00",
    )


def test_build_portfolio_weights_in_base_currency():
    body = build_portfolio(snapshot(), {1: PROFILES["VOO"], 2: PROFILES["AOR"]}, {})
    assert body["total"] == pytest.approx(4050)
    weights = {p["symbol"]: p["weight"] for p in body["positions"]}
    assert weights == pytest.approx({"VOO": 1 / 3, "AOR": 1 / 3, "D05": 1 / 3})
    alloc = {a["asset_class"]: a["weight"] for a in body["allocation"]}
    assert alloc["Equities"] == pytest.approx(2 / 3 + 0.6 / 3)
    assert alloc["Bonds"] == pytest.approx(0.4 / 3)
    assert sum(alloc.values()) == pytest.approx(1)
    assert "Unclassified" not in alloc


def test_build_portfolio_counts_cash_and_flags_missing_rates():
    snap = snapshot(cash={"USD": 500.0, "JPY": 1000.0})
    body = build_portfolio(snap, {1: PROFILES["VOO"], 2: PROFILES["AOR"]}, {})
    cash = next(p for p in body["positions"] if p["id"] == "cash:USD")
    assert cash["value_base"] == pytest.approx(675) and cash["split"] == {"Cash": 1.0}
    assert any("JPY" in w for w in body["warnings"])
    assert sum(a["weight"] for a in body["allocation"]) == pytest.approx(1)


# --- IB Gateway reading, against a stand-in for ib_async's client ----------------------


class FakeIB:
    def __init__(self):
        aapl = Contract(conId=265598, symbol="AAPL", secType="STK", currency="USD", exchange="NASDAQ")
        spy = Contract(conId=756733, symbol="SPY", secType="STK", currency="USD", exchange="ARCA")
        gone = Contract(conId=1, symbol="OLD", secType="STK", currency="USD", exchange="NYSE")
        self.items = [
            PortfolioItem(aapl, Decimal("10"), Decimal("250.5"), Decimal("2505"), Decimal("200"), Decimal("505"),
                          Decimal("0"), "U1"),
            PortfolioItem(spy, Decimal("2"), Decimal("600"), Decimal("1200"), Decimal("550"), Decimal("100"),
                          Decimal("0"), "U1"),
            PortfolioItem(gone, Decimal("0"), None, None, None, None, None, "U1"),  # closed today
        ]
        self.details_asked = []

    def isConnected(self):
        return True

    def managedAccounts(self):
        return ["U1"]

    def portfolio(self, account=""):
        return self.items

    def accountValues(self, account=""):
        return [av("NetLiquidation", "5000", "USD"), av("TotalCashBalance", "1295", "USD")]

    async def reqContractDetailsAsync(self, contract):
        self.details_asked.append(contract.conId)
        if contract.conId == 756733:
            c = Contract(conId=756733, symbol="SPY", primaryExchange="ARCA")
            return [ContractDetails(contract=c, longName="SPDR S&P 500 ETF TRUST", stockType="ETF")]
        c = Contract(conId=contract.conId, symbol="AAPL", primaryExchange="NASDAQ")
        return [ContractDetails(contract=c, longName="APPLE INC", stockType="COMMON", industry="Technology")]


def test_gateway_snapshot_reads_portfolio_and_caches_details():
    gw = IBGateway("ib-gateway", 4003, 17)
    gw._ib = FakeIB()
    snap = asyncio.run(gw._snapshot())
    assert snap.base_currency == "USD" and snap.cash == {"USD": 1295.0}
    aapl, spy = snap.holdings  # the closed position is dropped
    assert (aapl.name, aapl.industry, aapl.market_value, aapl.quantity) == ("APPLE INC", "Technology", 2505.0, 10.0)
    assert (spy.stock_type, spy.primary_exchange) == ("ETF", "ARCA")
    asyncio.run(gw._snapshot())
    assert sorted(gw._ib.details_asked) == [265598, 756733]  # asked once each


def test_gateway_not_connected_says_why():
    gw = IBGateway("ib-gateway", 4003, 17)
    gw._status.last_error = "ConnectionRefusedError: refused"
    with pytest.raises(IBUnavailable, match="refused"):
        asyncio.run(gw._snapshot())


# --- Routes ------------------------------------------------------------------------------


class FakeGateway:
    def __init__(self, snap=None, error=None):
        self.snap, self.error = snap, error

    def start(self):
        pass

    def stop(self):
        pass

    def snapshot(self):
        if self.error:
            raise IBUnavailable(self.error)
        return self.snap

    def status(self):
        return {"configured": True, "connected": self.error is None}


def make_client(tmp_path, gateway):
    settings = Settings(admin_key=ADMIN, db_path=str(tmp_path / "t.db"), cache_ttl_seconds=60,
                        static_dir=str(tmp_path / "x"))
    loader = lambda symbol: PROFILES.get(symbol)  # noqa: E731
    c = TestClient(create_app(settings, gateway=gateway, fund_profile_loader=loader))
    _, token = c.app.state.db.create_link("Friend")
    c.viewer = {"Authorization": f"Bearer {token}"}
    return c


def test_portfolio_route_and_overrides(tmp_path):
    holdings = [etf("VOO", "Vanguard S&P 500 ETF", con_id=1), etf("XYZ", "Mystery Fund", con_id=9)]
    c = make_client(tmp_path, FakeGateway(snapshot(holdings=holdings, cash={})))
    body = c.get("/api/portfolio", headers=AUTH).json()
    assert body["unclassified"] == ["XYZ"]
    assert {a["asset_class"]: a["weight"] for a in body["allocation"]}["Unclassified"] == pytest.approx(0.5)

    r = c.put("/api/portfolio/overrides/9", json={"symbol": "XYZ", "asset_class": "Bonds", "tag": "Value"},
              headers=AUTH)
    assert r.status_code == 200
    body = c.get("/api/portfolio", headers=AUTH).json()
    xyz = next(p for p in body["positions"] if p["symbol"] == "XYZ")
    assert xyz["split"] == {"Bonds": 1.0} and xyz["tag"] == "Value" and xyz["source"] == "override"
    assert body["unclassified"] == []

    assert c.delete("/api/portfolio/overrides/9", headers=AUTH).status_code == 204
    assert c.get("/api/portfolio", headers=AUTH).json()["unclassified"] == ["XYZ"]


def test_override_rejects_unknown_class(tmp_path):
    c = make_client(tmp_path, FakeGateway(snapshot()))
    r = c.put("/api/portfolio/overrides/1", json={"symbol": "VOO", "asset_class": "Crypto"}, headers=AUTH)
    assert r.status_code == 422


def test_portfolio_is_owner_only(tmp_path):
    c = make_client(tmp_path, FakeGateway(snapshot()))
    assert c.get("/api/portfolio", headers=c.viewer).status_code == 403
    assert c.get("/api/portfolio/status", headers=c.viewer).status_code == 403
    assert c.put("/api/portfolio/overrides/1", json={"symbol": "VOO", "asset_class": "Bonds"},
                 headers=c.viewer).status_code == 403
    assert c.get("/api/portfolio").status_code == 401


def test_gateway_down_or_not_set_up_is_503(tmp_path):
    c = make_client(tmp_path, FakeGateway(error="Not connected to IB Gateway yet"))
    r = c.get("/api/portfolio", headers=AUTH)
    assert r.status_code == 503 and "Not connected" in r.json()["detail"]

    (tmp_path / "b").mkdir()
    c = make_client(tmp_path / "b", None)
    assert c.get("/api/portfolio", headers=AUTH).status_code == 503
    assert c.get("/api/portfolio/status", headers=AUTH).json() == {"configured": False, "connected": False}
