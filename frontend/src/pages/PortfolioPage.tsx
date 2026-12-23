import { useCallback, useEffect, useState } from "react";
import { api, ApiError, AssetClass, GatewayStatus, PortfolioPosition, PortfolioResponse } from "../api";
import { formatRelative } from "../format";

/** Fixed colour per class (never by rank), so a class keeps its colour as weights change. */
const CLASS_COLOR: Record<AssetClass, string> = {
  Equities: "var(--s1)",
  Bonds: "var(--s2)",
  "Real Estate": "var(--s3)",
  Alternatives: "var(--s4)",
  Cash: "var(--s5)",
  Unclassified: "var(--c-unclassified)",
};
// Labels inside the light fills (aqua, yellow, gray) use dark ink; the rest white.
const DARK_INK = new Set<AssetClass>(["Real Estate", "Cash", "Unclassified"]);
const SOURCE_LABEL: Record<PortfolioPosition["source"], string> = {
  override: "Set by you",
  ibkr: "IBKR",
  category: "Fund category",
  name: "Fund name",
  holdings: "Fund holdings",
  none: "Unknown",
};

const money = (v: number | null, digits = 0) =>
  v === null ? "—" : v.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
const pct = (v: number | null, digits = 1) => (v === null ? "—" : `${(v * 100).toFixed(digits)}%`);

export default function PortfolioPage() {
  const [data, setData] = useState<PortfolioResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<GatewayStatus | null>(null);
  const [loading, setLoading] = useState(false);
  const [filter, setFilter] = useState<AssetClass | null>(null);

  const refresh = useCallback(() => {
    setLoading(true);
    api
      .portfolio()
      .then((d) => {
        setData(d);
        setStatus(d.gateway);
        setError(null);
      })
      .catch((e) => {
        setError(e.message);
        // Say how the gateway connection is doing, so "can't reach IBKR" has a reason.
        if (e instanceof ApiError && e.status === 503) api.portfolioStatus().then(setStatus, () => {});
      })
      .finally(() => setLoading(false));
  }, []);

  useEffect(refresh, [refresh]);

  const shown = data?.positions.filter((p) => !filter || (p.split[filter] ?? 0) > 0) ?? [];

  return (
    <main className="portfolio-page">
      <div className="sum-head watch-head">
        <div>
          <h1>Portfolio</h1>
          <p className="muted">
            {data && !data.can_edit ? "The owner's" : "Your"} IBKR holdings by weight and asset class. A fund counts as
            what it holds: a REIT ETF is Real Estate, a gold ETF Alternatives, a 60/40 fund splits between Equities and
            Bonds.
          </p>
        </div>
        <button className="pill" onClick={refresh} disabled={loading}>
          {loading ? "Refreshing…" : "Refresh"}
        </button>
      </div>

      {status && <GatewayLine status={status} />}
      {error && (
        <div className="card error">
          {error}
          {status?.configured && !status.connected && (
            <p className="muted pf-hint">
              If the gateway is waiting to log in, approve the IBKR Mobile prompt on your phone. This page works again
              within a minute of that.
            </p>
          )}
        </div>
      )}
      {!data && !error && (
        <p className="muted watch-loading">
          <span className="spinner" /> Loading holdings from IBKR…
        </p>
      )}

      {data && (
        <div className={loading ? "stale" : ""}>
          <section className="card">
            <div className="pf-total">
              <span className="pf-hero">
                {money(data.total)} <span className="pf-ccy">{data.base_currency}</span>
              </span>
              <span className="muted">
                {data.account} · prices from IBKR, {formatRelative(data.as_of)}
                {data.net_liquidation !== null && ` · net liquidation ${money(data.net_liquidation)}`}
              </span>
            </div>
            <AllocationBar data={data} />
            <AllocationTable data={data} filter={filter} onFilter={setFilter} />
            {data.tags.length > 0 && (
              <p className="pf-tags">
                <span className="muted">Styles</span>
                {data.tags.map((t) => (
                  <span key={t.tag} className="pf-tag">
                    {t.tag} {pct(t.weight)}
                  </span>
                ))}
              </p>
            )}
          </section>

          {data.can_edit && data.unclassified.length > 0 && (
            <div className="card pf-notice">
              {data.unclassified.length === 1 ? "1 holding needs" : `${data.unclassified.length} holdings need`} a
              class, since no fund data was found: <strong>{data.unclassified.join(", ")}</strong>. Pick one with Edit
              below.
            </div>
          )}
          {data.warnings.map((w) => (
            <div key={w} className="card pf-notice">
              {w}
            </div>
          ))}

          <section className="card pf-holdings">
            <div className="pf-holdings-head">
              <h2>Holdings{filter && ` · ${filter}`}</h2>
              {filter && (
                <button className="link-button" onClick={() => setFilter(null)}>
                  Show all
                </button>
              )}
            </div>
            <div className="pf-scroll">
              <table>
                <thead>
                  <tr>
                    <th>Holding</th>
                    <th className="num">Weight</th>
                    <th className="num">Value ({data.base_currency})</th>
                    <th className="num">Unrealized P&L</th>
                    <th>Asset class</th>
                    <th>Style</th>
                    {data.can_edit && <th />}
                  </tr>
                </thead>
                <tbody>
                  {shown.map((p) => (
                    <HoldingRow key={p.id} p={p} data={data} onSaved={refresh} />
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      )}
    </main>
  );
}

function GatewayLine({ status: s }: { status: GatewayStatus }) {
  if (!s.configured) return null;
  const drops = s.recent_disconnects?.length ?? 0;
  return (
    <p className={`pf-gateway ${s.connected ? "ok" : "down"}`}>
      <span className="pf-dot" aria-hidden />
      {s.connected
        ? `IB Gateway connected${s.connected_since ? ` since ${new Date(s.connected_since).toLocaleString()}` : ""}`
        : `IB Gateway not connected${s.last_attempt ? ` (last try ${formatRelative(s.last_attempt)})` : ""}`}
      {drops > 0 &&
        ` · ${drops} drop${drops > 1 ? "s" : ""} recently, last ${formatRelative(s.recent_disconnects![drops - 1])}`}
    </p>
  );
}

/** One whole split into parts: the share is printed inside each part wide enough to hold it. */
function AllocationBar({ data }: { data: PortfolioResponse }) {
  const [hover, setHover] = useState<string | null>(null);
  const parts = data.allocation.filter((a) => a.weight > 0);
  const active = parts.find((a) => a.asset_class === hover);
  return (
    <div className="pf-bar-wrap">
      <div
        className="pf-bar"
        role="img"
        aria-label={parts.map((a) => `${a.asset_class} ${pct(a.weight)}`).join(", ")}
        onMouseLeave={() => setHover(null)}
      >
        {parts.map((a) => (
          <div
            key={a.asset_class}
            className="pf-seg"
            tabIndex={0}
            style={{
              flexGrow: a.weight,
              background: CLASS_COLOR[a.asset_class],
              color: DARK_INK.has(a.asset_class) ? "#16181d" : "#fff",
            }}
            onMouseEnter={() => setHover(a.asset_class)}
            onFocus={() => setHover(a.asset_class)}
            onBlur={() => setHover(null)}
          >
            {a.weight >= 0.07 && pct(a.weight, 0)}
          </div>
        ))}
      </div>
      <p className="pf-bar-tip muted" aria-live="polite">
        {active
          ? `${active.asset_class}: ${pct(active.weight)} · ${money(active.value)} ${data.base_currency}`
          : "Hover or tab through the bar for each class's amount."}
      </p>
    </div>
  );
}

function AllocationTable({
  data,
  filter,
  onFilter,
}: {
  data: PortfolioResponse;
  filter: AssetClass | null;
  onFilter: (c: AssetClass | null) => void;
}) {
  return (
    <table className="pf-alloc">
      <thead>
        <tr>
          <th>Asset class</th>
          <th className="num">Weight</th>
          <th className="num">Value ({data.base_currency})</th>
        </tr>
      </thead>
      <tbody>
        {data.allocation.map((a) => (
          <tr
            key={a.asset_class}
            className={`pf-alloc-row${filter === a.asset_class ? " selected" : ""}`}
            onClick={() => onFilter(filter === a.asset_class ? null : a.asset_class)}
          >
            <td>
              <span className="pf-swatch" style={{ background: CLASS_COLOR[a.asset_class] }} />
              <button className="link-button pf-class-link" aria-pressed={filter === a.asset_class}>
                {a.asset_class}
              </button>
            </td>
            <td className="num">{pct(a.weight)}</td>
            <td className="num">{money(a.value)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function SplitLabel({ split }: { split: PortfolioPosition["split"] }) {
  const parts = Object.entries(split) as [AssetClass, number][];
  return (
    <span className="pf-split">
      {parts.map(([cls, frac]) => (
        <span key={cls} className="pf-chip">
          <span className="pf-swatch" style={{ background: CLASS_COLOR[cls] }} />
          {parts.length > 1 && `${pct(frac, 0)} `}
          {cls}
        </span>
      ))}
    </span>
  );
}

function HoldingRow({ p, data, onSaved }: { p: PortfolioPosition; data: PortfolioResponse; onSaved: () => void }) {
  const [editing, setEditing] = useState(false);
  const [cls, setCls] = useState<string>(p.override?.asset_class ?? "");
  // "auto" keeps the automatic tag, "" means no tag.
  const [tag, setTag] = useState<string>(p.override?.tag ?? "auto");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const editable = data.can_edit && p.con_id !== null;

  const save = () => {
    if (p.con_id === null) return;
    setBusy(true);
    setErr(null);
    const req =
      !cls && tag === "auto"
        ? api.clearPortfolioOverride(p.con_id)
        : api.setPortfolioOverride(p.con_id, p.symbol, cls || null, tag === "auto" ? null : tag);
    req
      .then(() => {
        setEditing(false);
        onSaved();
      })
      .catch((e) => setErr(e.message))
      .finally(() => setBusy(false));
  };

  const pnl = p.unrealized_pnl;
  return (
    <tr>
      <td>
        <strong>{p.symbol}</strong>
        <span className="pf-name muted">{p.name !== p.symbol ? p.name : `${p.sec_type} · ${p.currency}`}</span>
      </td>
      <td className="num">{pct(p.weight)}</td>
      <td className="num">{money(p.value_base)}</td>
      <td className={`num ${pnl === null ? "" : pnl >= 0 ? "up" : "down"}`}>
        {pnl === null ? "—" : `${pnl >= 0 ? "+" : ""}${money(pnl)} ${p.currency}`}
      </td>
      <td title={p.reason}>
        {editing ? (
          <select value={cls} onChange={(e) => setCls(e.target.value)} aria-label={`Asset class for ${p.symbol}`}>
            <option value="">Automatic</option>
            {data.asset_classes.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        ) : (
          <>
            <SplitLabel split={p.split} />
            <span className="pf-source muted">{SOURCE_LABEL[p.source]}</span>
          </>
        )}
      </td>
      <td>
        {editing ? (
          <select value={tag} onChange={(e) => setTag(e.target.value)} aria-label={`Style for ${p.symbol}`}>
            <option value="auto">Automatic</option>
            <option value="">None</option>
            {data.tag_options.map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
          </select>
        ) : (
          p.tag && <span className="pf-tag">{p.tag}</span>
        )}
      </td>
      {data.can_edit && (
        <td>
          <div className="pf-actions">
            {editable &&
              (editing ? (
                <>
                  <button onClick={save} disabled={busy}>
                    {busy ? "Saving…" : "Save"}
                  </button>
                  <button className="link-button" onClick={() => setEditing(false)} disabled={busy}>
                    Cancel
                  </button>
                  {err && <span className="error-text">{err}</span>}
                </>
              ) : (
                <button className="link-button" onClick={() => setEditing(true)}>
                  Edit
                </button>
              ))}
          </div>
        </td>
      )}
    </tr>
  );
}
