import { FormEvent, useCallback, useEffect, useState } from "react";
import { api, PrivacySettings, TailnetUser } from "../api";
import { formatRelative } from "../format";

export default function SettingsPage() {
  return (
    <main className="settings-page">
      <div className="sum-head">
        <h1>Settings</h1>
      </div>
      <PrivacySection />
    </main>
  );
}

function PrivacySection() {
  const [data, setData] = useState<PrivacySettings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [login, setLogin] = useState("");
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .privacySettings()
      .then(setData)
      .catch((e) => setError(e.message));
  }, []);
  useEffect(load, [load]);

  const run = (key: string, call: () => Promise<PrivacySettings>, after?: () => void) => {
    setBusy(key);
    setError(null);
    call()
      .then((d) => {
        setData(d);
        after?.();
      })
      .catch((e) => setError(e.message))
      .finally(() => setBusy(null));
  };

  const allow = (who: string, after?: () => void) => run(`allow:${who}`, () => api.allowPortfolioViewer(who), after);
  const remove = (who: string) => run(`remove:${who}`, () => api.removePortfolioViewer(who));

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (login.trim()) allow(login.trim(), () => setLogin(""));
  };

  return (
    <section className="card settings-section">
      <h2>Privacy</h2>
      <h3>Who can see your portfolio</h3>
      <p className="muted settings-lead">
        People on your tailnet can open the Portfolio page only after you allow them here. They see it read-only, with
        your account number hidden, and can browse the rest of the app the way a share-link viewer does. They can't
        change classifications, the watchlist or settings. Removing someone takes effect immediately. Share links never
        see the portfolio.
      </p>

      {error && <div className="card error">{error}</div>}
      {!data && !error && <p className="muted">Loading…</p>}

      {data && !data.tailscale_auth && (
        <div className="card pf-notice">
          Tailnet sign-in is off (<code>TAILSCALE_AUTH</code>), so the app can't tell who is on your tailnet, and nobody
          can be added here.
        </div>
      )}
      {data?.open_to_tailnet && (
        <div className="card error">
          <strong>Everyone on your tailnet is treated as you</strong>, because <code>TAILSCALE_ALLOWED_LOGINS</code>{" "}
          isn't set. They already see your portfolio and can change everything, so this list can't keep anyone out. Set{" "}
          <code>TAILSCALE_ALLOWED_LOGINS</code> to your own login in <code>~/.zshrc</code> on the Mac mini and run{" "}
          <code>./deploy/deploy.sh</code>; then only the people below get in.
        </div>
      )}

      {data && data.tailscale_auth && (
        <>
          {data.owner_logins.length > 0 && (
            <p className="settings-you">
              <span className="muted">You:</span> {data.owner_logins.join(", ")}
            </p>
          )}

          <h4>Allowed</h4>
          {data.portfolio_viewers.length === 0 ? (
            <p className="muted">Nobody else yet.</p>
          ) : (
            <ul className="settings-people">
              {data.portfolio_viewers.map((v) => (
                <Person
                  key={v.login}
                  user={v}
                  detail={`allowed ${formatRelative(v.added_at)}${
                    v.last_seen ? ` · last visit ${formatRelative(v.last_seen)}` : " · hasn't visited yet"
                  }`}
                >
                  <button
                    className="link-button danger-link"
                    onClick={() => remove(v.login)}
                    disabled={busy !== null}
                    aria-label={`Remove ${v.login}`}
                  >
                    {busy === `remove:${v.login}` ? "Removing…" : "Remove"}
                  </button>
                </Person>
              ))}
            </ul>
          )}

          <form className="ticker-form settings-add" onSubmit={submit}>
            <label>
              <span>Allow a tailnet user by login</span>
              <input
                value={login}
                onChange={(e) => setLogin(e.target.value)}
                placeholder="name@example.com"
                type="email"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
              />
            </label>
            <button type="submit" disabled={busy !== null || !login.trim()}>
              {busy === `allow:${login.trim()}` ? "Allowing…" : "Allow"}
            </button>
          </form>

          <h4>Recently opened the app</h4>
          <p className="muted settings-note">
            Tailnet users show up here after they open the app, even though they can't get in yet.
          </p>
          {data.seen.length === 0 ? (
            <p className="muted">No one else so far.</p>
          ) : (
            <ul className="settings-people">
              {data.seen.map((u) => (
                <Person key={u.login} user={u} detail={u.last_seen ? `tried ${formatRelative(u.last_seen)}` : ""}>
                  <button className="link-button" onClick={() => allow(u.login)} disabled={busy !== null}>
                    {busy === `allow:${u.login}` ? "Allowing…" : "Allow"}
                  </button>
                </Person>
              ))}
            </ul>
          )}
        </>
      )}

      <p className="muted settings-note">
        People outside your tailnet use share links, managed on <a href="/admin">Manage links</a>.
      </p>
    </section>
  );
}

function Person({ user, detail, children }: { user: TailnetUser; detail: string; children: React.ReactNode }) {
  const named = user.name && user.name !== user.login;
  return (
    <li className="settings-person">
      <div className="settings-person-who">
        <strong>{named ? user.name : user.login}</strong>
        <span className="muted">
          {named && `${user.login} · `}
          {detail}
        </span>
      </div>
      {children}
    </li>
  );
}
