"""Portfolio analysis: weight each holding and sort it into an asset class.

Two separate labels per holding:

- **Asset class**: Equities, Bonds, Real Estate, Alternatives or Cash. These add
  up to 100% of the portfolio. A fund counts as what it holds, not as "ETF": a
  REIT ETF is Real Estate, a gold ETF Alternatives, a 60/40 fund splits 60%
  Equities / 40% Bonds. A fund that is at least 90% one class counts wholly as
  that class, so an S&P 500 ETF is 100% Equities rather than 98% plus slivers.
- **Style tag**: Momentum, Value, Quality, Growth, Dividend or Low Volatility,
  read from the fund's name. Shown alongside, never instead of, the asset class,
  so a momentum ETF is both Equities and Momentum without being counted twice.

The owner can override either label per holding; an override always wins.

Where the labels come from, in order: the owner's override; IBKR's security
type (bonds, crypto, options...); for a stock, IBKR's industry (REITs are Real
Estate); for a fund, Yahoo's fund category, then keywords in its name (gold,
bitcoin, managed futures), then what Yahoo says the fund holds. Anything still
unknown is Unclassified until the owner picks a class.
"""

import logging
import re
from dataclasses import dataclass, field

import yfinance as yf

from app.ibkr import AccountSnapshot, Holding

log = logging.getLogger(__name__)

EQUITIES, BONDS, REAL_ESTATE, ALTERNATIVES, CASH = "Equities", "Bonds", "Real Estate", "Alternatives", "Cash"
UNCLASSIFIED = "Unclassified"
ASSET_CLASSES = (EQUITIES, BONDS, REAL_ESTATE, ALTERNATIVES, CASH)
TAGS = ("Momentum", "Value", "Quality", "Growth", "Dividend", "Low Volatility")

# A fund at least this much one class counts wholly as that class.
WHOLE_THRESHOLD = 0.9
# In a split fund, parts smaller than this are folded into the rest.
MIN_PART = 0.02
# An equity fund at least this much real estate (by sector) counts as Real Estate.
REAL_ESTATE_SECTOR = 0.5

# --- Yahoo symbols ---------------------------------------------------------------

# IBKR primary exchange -> Yahoo suffix. US exchanges have none.
YAHOO_SUFFIX = {
    "LSE": ".L", "LSEETF": ".L", "LSEIOB1": ".IL",
    "SGX": ".SI",
    "SEHK": ".HK",
    "TSE": ".TO", "VENTURE": ".V",
    "ASX": ".AX",
    "IBIS": ".DE", "IBIS2": ".DE", "FWB": ".F", "FWB2": ".F", "SWB": ".SG",
    "AEB": ".AS", "SBF": ".PA", "ENEXT.BE": ".BR",
    "EBS": ".SW",
    "BVME": ".MI", "BVME.ETF": ".MI",
    "BM": ".MC",
    "TSEJ": ".T",
    "KSE": ".KS",
    "NSE": ".NS",
}
FUND_STOCK_TYPES = {"ETF", "ETN", "ETC", "ETP", "FUND", "CLOSED-END FUND", "MUTUAL FUND", "UNIT"}


def yahoo_symbol(h: Holding) -> str | None:
    """The Yahoo Finance symbol for an IBKR stock or fund, or None for other types."""
    if h.sec_type not in ("STK", "FUND"):
        return None
    symbol = h.symbol.replace(" ", "-")  # "BRK B" -> "BRK-B"
    suffix = YAHOO_SUFFIX.get(h.primary_exchange.upper(), "")
    if suffix == ".HK" and symbol.isdigit():
        symbol = symbol.zfill(4)
    return symbol + suffix


# --- Fund data from Yahoo -----------------------------------------------------------


@dataclass
class FundProfile:
    quote_type: str | None = None  # "ETF", "EQUITY", "MUTUALFUND"
    name: str | None = None
    category: str | None = None  # Yahoo/Morningstar category, US funds only
    sector: str | None = None  # stocks only
    # Fractions of the fund: stockPosition, bondPosition, cashPosition,
    # preferredPosition, convertiblePosition, otherPosition.
    asset_classes: dict[str, float] = field(default_factory=dict)
    sector_weightings: dict[str, float] = field(default_factory=dict)


def download_fund_profile(symbol: str) -> FundProfile | None:
    try:
        t = yf.Ticker(symbol)
        info = t.info or {}
    except Exception as exc:
        log.info("no Yahoo profile for %s: %s", symbol, exc)
        return None
    if not info.get("quoteType"):
        return None
    profile = FundProfile(
        quote_type=info.get("quoteType"),
        name=info.get("longName") or info.get("shortName"),
        category=info.get("category"),
        sector=info.get("sector"),
    )
    if profile.quote_type in ("ETF", "MUTUALFUND"):
        try:
            fd = t.funds_data
            profile.asset_classes = {k: float(v) for k, v in (fd.asset_classes or {}).items() if v}
            profile.sector_weightings = {k: float(v) for k, v in (fd.sector_weightings or {}).items() if v}
        except Exception as exc:
            log.info("no fund holdings for %s: %s", symbol, exc)
    return profile


# --- Classification ------------------------------------------------------------------


@dataclass
class Classification:
    split: dict[str, float]  # asset class -> fraction of the holding; sums to 1
    tag: str | None
    source: str  # "override", "ibkr", "category", "name", "holdings", "none"
    reason: str


ALT_CATEGORY = re.compile(
    r"commodit|digital asset|systematic trend|managed futures|market neutral|multistrategy|"
    r"event driven|macro trading|long-short|relative value",
    re.I,
)
REAL_ESTATE_CATEGORY = re.compile(r"real estate", re.I)
ALT_NAME = re.compile(
    r"\b(gold|silver|platinum|palladium|precious metals?|commodit(y|ies)|bitcoin|ether(eum)?|crypto|"
    r"managed futures|trend following)\b",
    re.I,
)
MINERS = re.compile(r"\bminers?\b|\bmining\b", re.I)
REAL_ESTATE_NAME = re.compile(r"\b(real estate|reits?|property)\b", re.I)
TAG_PATTERNS = [
    ("Momentum", re.compile(r"\bmomentum\b", re.I)),
    ("Low Volatility", re.compile(r"\b(min(imum)?|low) vol(atility)?\b", re.I)),
    ("Quality", re.compile(r"\bquality\b", re.I)),
    ("Value", re.compile(r"\bvalue\b", re.I)),
    ("Growth", re.compile(r"\bgrowth\b", re.I)),
    ("Dividend", re.compile(r"\b(dividend|div(idend)? yield|high yield equity|income equity)\b", re.I)),
]
# Yahoo fund holdings -> asset class.
HOLDING_CLASS = {
    "stockPosition": EQUITIES,
    "bondPosition": BONDS,
    "preferredPosition": BONDS,
    "convertiblePosition": BONDS,
    "cashPosition": CASH,
    "otherPosition": ALTERNATIVES,
}


def guess_tag(*texts: str | None) -> str | None:
    text = " ".join(t for t in texts if t)
    for tag, pattern in TAG_PATTERNS:
        if pattern.search(text):
            return tag
    return None


def _whole(cls: str, tag: str | None, source: str, reason: str) -> Classification:
    return Classification({cls: 1.0}, tag, source, reason)


def is_fund(h: Holding, profile: FundProfile | None) -> bool:
    if h.sec_type == "FUND" or h.stock_type.upper() in FUND_STOCK_TYPES:
        return True
    return bool(profile and profile.quote_type in ("ETF", "MUTUALFUND"))


def look_through(profile: FundProfile) -> dict[str, float] | None:
    """Asset-class split from what a fund holds, or None when Yahoo has no holdings data."""
    parts: dict[str, float] = {}
    for key, value in profile.asset_classes.items():
        cls = HOLDING_CLASS.get(key)
        if cls and value > 0:
            parts[cls] = parts.get(cls, 0.0) + value
    total = sum(parts.values())
    if total <= 0:
        return None
    parts = {k: v / total for k, v in parts.items()}
    if EQUITIES in parts and profile.sector_weightings.get("realestate", 0) >= REAL_ESTATE_SECTOR:
        parts[REAL_ESTATE] = parts.get(REAL_ESTATE, 0.0) + parts.pop(EQUITIES)
    top, share = max(parts.items(), key=lambda kv: kv[1])
    if share >= WHOLE_THRESHOLD:
        return {top: 1.0}
    kept = {k: v for k, v in parts.items() if v >= MIN_PART}
    total = sum(kept.values())
    return {k: v / total for k, v in sorted(kept.items(), key=lambda kv: -kv[1])}


def classify(h: Holding, profile: FundProfile | None, override: dict | None = None) -> Classification:
    auto = _auto(h, profile)
    if not override:
        return auto
    tag = auto.tag
    if override.get("tag") is not None:
        tag = override["tag"] or None  # "" means "no tag"
    if override.get("asset_class"):
        return _whole(override["asset_class"], tag, "override", "Set by you")
    return Classification(auto.split, tag, auto.source, auto.reason)


def _auto(h: Holding, profile: FundProfile | None) -> Classification:
    name = h.name if h.name and h.name != h.symbol else (profile.name if profile else None) or h.name
    category = profile.category if profile else None
    tag = guess_tag(name, profile.name if profile else None, category)
    st = h.sec_type.upper()

    if st in ("BOND", "BILL"):
        return _whole(BONDS, tag, "ibkr", "IBKR security type: bond")
    if st in ("CASH",):
        return _whole(CASH, tag, "ibkr", "IBKR security type: currency")
    if st in ("CRYPTO", "CMDTY"):
        return _whole(ALTERNATIVES, tag, "ibkr", f"IBKR security type: {st.lower()}")
    if st in ("OPT", "FOP", "FUT", "WAR", "IOPT", "CFD"):
        return _whole(ALTERNATIVES, tag, "ibkr", "Derivative")

    if not is_fund(h, profile):
        ib_says = f"{h.industry} {h.category}".strip()
        if h.stock_type.upper() == "REIT" or REAL_ESTATE_NAME.search(ib_says) or (
            profile and profile.sector == "Real Estate"
        ):
            return _whole(REAL_ESTATE, tag, "ibkr", f"Stock in real estate ({ib_says or profile.sector})")
        return _whole(EQUITIES, tag, "ibkr", f"Stock{f' ({ib_says})' if ib_says else ''}")

    # A fund: what it invests in.
    if category and REAL_ESTATE_CATEGORY.search(category):
        return _whole(REAL_ESTATE, tag, "category", f"Fund category: {category}")
    if category and ALT_CATEGORY.search(category):
        return _whole(ALTERNATIVES, tag, "category", f"Fund category: {category}")
    names = " ".join(n for n in (name, profile.name if profile else None) if n)
    if ALT_NAME.search(names) and not MINERS.search(names):
        return _whole(ALTERNATIVES, tag, "name", f"Fund name mentions {ALT_NAME.search(names).group(0).lower()}")
    split = look_through(profile) if profile else None
    if split:
        parts = ", ".join(f"{v:.0%} {k}" for k, v in split.items())
        return Classification(split, tag, "holdings", f"Fund holdings: {parts}")
    if REAL_ESTATE_NAME.search(names):
        return _whole(REAL_ESTATE, tag, "name", "Fund name mentions real estate")
    return Classification({UNCLASSIFIED: 1.0}, tag, "none", "No fund data found; pick a class")


# --- The portfolio view ------------------------------------------------------------------


def build_portfolio(snap: AccountSnapshot, profiles: dict[int, FundProfile | None], overrides: dict[int, dict]) -> dict:
    """Weights, classes and the allocation by class, all in the account's base currency."""
    base = snap.base_currency
    rows = []
    warnings = []

    def to_base(amount: float | None, currency: str) -> float | None:
        if amount is None:
            return None
        rate = snap.fx.get(currency)
        if rate is None:
            return None
        return amount * rate

    for h in snap.holdings:
        c = classify(h, profiles.get(h.con_id), overrides.get(h.con_id))
        value_base = to_base(h.market_value, h.currency)
        if value_base is None:
            warnings.append(f"{h.symbol}: no {h.currency}→{base} rate or price from IBKR; left out of the weights")
        rows.append(
            {
                "id": str(h.con_id),
                "con_id": h.con_id,
                "symbol": h.symbol,
                "name": h.name,
                "sec_type": h.sec_type,
                "currency": h.currency,
                "exchange": h.primary_exchange,
                "quantity": h.quantity,
                "price": h.price,
                "market_value": h.market_value,
                "value_base": value_base,
                "avg_cost": h.avg_cost,
                "unrealized_pnl": h.unrealized_pnl,
                "split": c.split,
                "tag": c.tag,
                "source": c.source,
                "reason": c.reason,
                "override": overrides.get(h.con_id),
            }
        )
    for currency, amount in sorted(snap.cash.items()):
        if not amount:
            continue
        value_base = to_base(amount, currency)
        if value_base is None:
            warnings.append(f"Cash {currency}: no {currency}→{base} rate from IBKR; left out of the weights")
        rows.append(
            {
                "id": f"cash:{currency}",
                "con_id": None,
                "symbol": currency,
                "name": f"{currency} cash",
                "sec_type": "CASH",
                "currency": currency,
                "exchange": "",
                "quantity": amount,
                "price": None,
                "market_value": amount,
                "value_base": value_base,
                "avg_cost": None,
                "unrealized_pnl": None,
                "split": {CASH: 1.0},
                "tag": None,
                "source": "ibkr",
                "reason": "Cash balance",
                "override": None,
            }
        )

    total = sum(r["value_base"] for r in rows if r["value_base"] is not None)
    by_class = {cls: 0.0 for cls in (*ASSET_CLASSES, UNCLASSIFIED)}
    by_tag: dict[str, float] = {}
    for r in rows:
        v = r["value_base"]
        r["weight"] = v / total if v is not None and total else None
        if v is None:
            continue
        for cls, frac in r["split"].items():
            by_class[cls] = by_class.get(cls, 0.0) + v * frac
        if r["tag"]:
            by_tag[r["tag"]] = by_tag.get(r["tag"], 0.0) + v

    rows.sort(key=lambda r: -(r["value_base"] or 0))
    allocation = [
        {"asset_class": cls, "value": v, "weight": v / total if total else 0.0}
        for cls, v in by_class.items()
        if v != 0 or cls in ASSET_CLASSES
    ]
    tags = [
        {"tag": t, "value": v, "weight": v / total if total else 0.0}
        for t, v in sorted(by_tag.items(), key=lambda kv: -kv[1])
    ]
    return {
        "account": snap.account,
        "base_currency": base,
        "as_of": snap.as_of,
        "net_liquidation": snap.net_liquidation,
        "total": total,
        "allocation": allocation,
        "tags": tags,
        "positions": rows,
        "unclassified": [r["symbol"] for r in rows if UNCLASSIFIED in r["split"]],
        "warnings": warnings,
        "asset_classes": list(ASSET_CLASSES),
        "tag_options": list(TAGS),
    }
