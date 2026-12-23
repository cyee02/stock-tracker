"""Holdings, cash and prices from Interactive Brokers through IB Gateway.

IB Gateway runs as its own container (see docker-compose.yml) and stays logged
in to IBKR. This module keeps one read-only API connection to it open: a
background thread owns an asyncio loop and an ib_async `IB` client, reconnects
when the gateway restarts (it does every night, and after a weekly 2FA login),
and keeps a record of the connection so the app can show how stable it is.

The connection is read-only (`readonly=True` here, and `READ_ONLY_API=yes` on the
gateway), so nothing in this app can place or change orders.

IBKR's account updates carry each position's market price and value, refreshed
by IBKR every few minutes, plus cash balances and exchange rates to the base
currency, so the portfolio needs no other price source.
"""

import asyncio
import datetime as dt
import logging
import threading
from dataclasses import dataclass, field

log = logging.getLogger(__name__)
# ib_async logs every refused connect as an ERROR, every CHECK_SECONDS while the
# gateway restarts or waits for a 2FA login. _connect logs once per new error instead.
logging.getLogger("ib_async.client").setLevel(logging.CRITICAL)

# How often the keep-alive loop checks the connection and reconnects if needed.
CHECK_SECONDS = 20
# Disconnects remembered for the status view.
MAX_EVENTS = 20


class IBUnavailable(Exception):
    """The gateway can't be reached, isn't logged in, or isn't set up."""


@dataclass
class Holding:
    con_id: int
    symbol: str
    sec_type: str  # STK, BOND, OPT, FUT, CRYPTO, ...
    currency: str
    primary_exchange: str
    name: str
    quantity: float
    price: float | None
    market_value: float | None  # in `currency`
    avg_cost: float | None
    unrealized_pnl: float | None
    # From IBKR's contract details: "ETF", "COMMON", "REIT", ... and IBKR's own
    # industry / category ("Real Estate" / "REITS" for a REIT).
    stock_type: str = ""
    industry: str = ""
    category: str = ""


@dataclass
class AccountSnapshot:
    account: str
    base_currency: str
    net_liquidation: float | None
    holdings: list[Holding]
    cash: dict[str, float]  # currency -> balance
    fx: dict[str, float]  # currency -> rate to the base currency
    as_of: str


@dataclass
class _Status:
    connected: bool = False
    connected_since: str | None = None
    last_error: str | None = None
    last_attempt: str | None = None
    accounts: list[str] = field(default_factory=list)
    reconnects: int = 0
    disconnects: list[str] = field(default_factory=list)  # timestamps, newest last


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _f(x) -> float | None:
    """ib_async hands numbers over as Decimal (or None / NaN when IBKR has none)."""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if v != v else v  # NaN


def account_values(values) -> tuple[str, float | None, dict[str, float], dict[str, float]]:
    """Base currency, net liquidation, cash by currency and FX rates from IBKR account values.

    IBKR reports NetLiquidation in the base currency, TotalCashBalance once per
    currency held (plus a "BASE" total, skipped here), and ExchangeRate per
    currency as the rate to the base currency.
    """
    base = ""
    net_liq = None
    cash: dict[str, float] = {}
    fx: dict[str, float] = {}
    for v in values:
        if v.tag == "NetLiquidation" and v.currency and v.currency != "BASE":
            base, net_liq = v.currency, _f(v.value)
        elif v.tag == "TotalCashBalance" and v.currency and v.currency != "BASE":
            amount = _f(v.value)
            if amount:
                cash[v.currency] = amount
        elif v.tag == "ExchangeRate" and v.currency and v.currency != "BASE":
            rate = _f(v.value)
            if rate:
                fx[v.currency] = rate
    if base:
        fx.setdefault(base, 1.0)
    return base, net_liq, cash, fx


class IBGateway:
    """A long-lived, read-only connection to IB Gateway, usable from any thread."""

    def __init__(self, host: str, port: int, client_id: int, account: str = "", timeout: float = 15):
        self.host = host
        self.port = port
        self.client_id = client_id
        self.account = account
        self.timeout = timeout
        self._status = _Status()
        self._details: dict[int, object] = {}  # conId -> ContractDetails
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ib = None
        self._task: asyncio.Task | None = None
        self._lock = threading.Lock()

    # --- lifecycle -------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name="ib-gateway", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        loop = self._loop
        if loop is None:
            return

        def _shutdown():
            if self._ib is not None and self._ib.isConnected():
                self._ib.disconnect()
            if self._task is not None and not self._task.done():
                # Stop the loop once the keep-alive task has finished cancelling.
                self._task.add_done_callback(lambda _: loop.stop())
                self._task.cancel()
            else:
                loop.stop()

        loop.call_soon_threadsafe(_shutdown)

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._task = self._loop.create_task(self._keepalive())
        self._loop.run_forever()

    async def _keepalive(self) -> None:
        from ib_async import IB

        self._ib = IB()
        self._ib.disconnectedEvent += self._on_disconnect
        while True:
            if not self._ib.isConnected():
                await self._connect()
            await asyncio.sleep(CHECK_SECONDS)

    async def _connect(self) -> None:
        from ib_async import StartupFetch

        s = self._status
        s.last_attempt = _now()
        try:
            await self._ib.connectAsync(
                self.host,
                self.port,
                clientId=self.client_id,
                timeout=self.timeout,
                readonly=True,
                account=self.account,
                # Positions and the account's portfolio/value stream; no orders or executions.
                fetchFields=StartupFetch.POSITIONS | StartupFetch.ACCOUNT_UPDATES,
            )
        except Exception as exc:
            # Refused while the gateway restarts or waits for a 2FA login.
            msg = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            if msg != s.last_error:
                log.warning("IB Gateway at %s:%s not reachable: %s", self.host, self.port, msg)
            s.last_error = msg
            if self._ib.isConnected():
                self._ib.disconnect()
            return
        accounts = self._ib.managedAccounts()
        s.accounts = accounts
        if not self.account and len(accounts) > 1:
            s.last_error = (
                f"This login manages {len(accounts)} accounts; set IB_ACCOUNT to one of: {', '.join(accounts)}"
            )
            self._ib.disconnect()
            return
        if s.connected_since is not None or s.disconnects:
            s.reconnects += 1
        s.connected = True
        s.connected_since = _now()
        s.last_error = None
        log.info("connected to IB Gateway at %s:%s", self.host, self.port)

    def _on_disconnect(self) -> None:
        s = self._status
        if s.connected:
            s.disconnects = (s.disconnects + [_now()])[-MAX_EVENTS:]
            log.info("IB Gateway connection dropped")
        s.connected = False
        s.connected_since = None

    def _call(self, coro_fn, timeout: float):
        if self._loop is None:
            raise IBUnavailable("IB Gateway connection hasn't started")
        fut = asyncio.run_coroutine_threadsafe(coro_fn(), self._loop)
        try:
            return fut.result(timeout)
        except TimeoutError:
            fut.cancel()
            raise IBUnavailable("IB Gateway didn't answer in time")

    # --- reading ---------------------------------------------------------------

    def status(self) -> dict:
        s = self._status
        return {
            "configured": True,
            "host": f"{self.host}:{self.port}",
            "connected": s.connected,
            "connected_since": s.connected_since,
            "last_error": s.last_error,
            "last_attempt": s.last_attempt,
            "accounts": s.accounts,
            "reconnects": s.reconnects,
            "recent_disconnects": list(s.disconnects),
        }

    def snapshot(self) -> AccountSnapshot:
        with self._lock:
            return self._call(self._snapshot, self.timeout + 30)

    async def _snapshot(self) -> AccountSnapshot:
        ib = self._ib
        if ib is None or not ib.isConnected():
            raise IBUnavailable(self._status.last_error or "Not connected to IB Gateway yet")
        account = self.account or (ib.managedAccounts() or [""])[0]
        items = [p for p in ib.portfolio(account) if _f(p.position)]
        await self._fetch_details([p.contract.conId for p in items])
        base, net_liq, cash, fx = account_values(ib.accountValues(account))
        holdings = []
        for p in items:
            c = p.contract
            d = self._details.get(c.conId)
            holdings.append(
                Holding(
                    con_id=c.conId,
                    # Options and futures need their local symbol ("AAPL  261218C00200000") to tell apart.
                    symbol=c.symbol if c.secType in ("STK", "FUND") else (c.localSymbol or c.symbol),
                    sec_type=c.secType,
                    currency=c.currency,
                    primary_exchange=(d.contract.primaryExchange if d else "") or c.primaryExchange or c.exchange,
                    name=(d.longName if d else "") or c.symbol,
                    quantity=_f(p.position) or 0.0,
                    price=_f(p.marketPrice),
                    market_value=_f(p.marketValue),
                    avg_cost=_f(p.averageCost),
                    unrealized_pnl=_f(p.unrealizedPNL),
                    stock_type=(d.stockType if d else "") or "",
                    industry=(d.industry if d else "") or "",
                    category=(d.category if d else "") or "",
                )
            )
        return AccountSnapshot(
            account=account,
            base_currency=base,
            net_liquidation=net_liq,
            holdings=holdings,
            cash=cash,
            fx=fx,
            as_of=_now(),
        )

    async def _fetch_details(self, con_ids: list[int]) -> None:
        """Contract details (name, ETF/REIT type, industry) for holdings not seen before."""
        from ib_async import Contract

        missing = [c for c in con_ids if c not in self._details]

        async def one(con_id: int):
            try:
                found = await asyncio.wait_for(self._ib.reqContractDetailsAsync(Contract(conId=con_id)), 10)
            except Exception as exc:
                log.info("no contract details for %s: %s", con_id, exc)
                return
            if found:
                self._details[con_id] = found[0]

        await asyncio.gather(*(one(c) for c in missing))
