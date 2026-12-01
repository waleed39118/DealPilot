import type { SystemStatus } from "@dealpilot/shared";
import type { Session } from "@supabase/supabase-js";
import { useCallback, useEffect, useState } from "react";

import { MfaPrompt } from "./components/MfaPrompt";
import { Card } from "./components/ui";
import { api, supabase } from "./lib/clients";
import { useI18n } from "./lib/i18n";
import { Approvals } from "./pages/Approvals";
import { Dashboard } from "./pages/Dashboard";
import { Deals } from "./pages/Deals";
import { Login } from "./pages/Login";
import { Projects } from "./pages/Projects";
import { Settings } from "./pages/Settings";

type Page = "dashboard" | "deals" | "approvals" | "projects" | "settings";
const PAGES: { id: Page; icon: string }[] = [
  { id: "dashboard", icon: "◉" }, { id: "deals", icon: "⇄" }, { id: "approvals", icon: "✓" },
  { id: "projects", icon: "▣" }, { id: "settings", icon: "⚙" },
];

export function App() {
  const { tr } = useI18n();
  const [session, setSession] = useState<Session | null>(null);
  const [ready, setReady] = useState(false);
  const [page, setPage] = useState<Page>("dashboard");
  const [status, setStatus] = useState<SystemStatus | null>(null);
  const [pending, setPending] = useState(0);
  const [mfaNeeded, setMfaNeeded] = useState(false);

  useEffect(() => {
    void supabase.auth.getSession().then(({ data }) => {
      setSession(data.session);
      setReady(true);
    });
    const { data } = supabase.auth.onAuthStateChange((_event, next) => setSession(next));
    return () => data.subscription.unsubscribe();
  }, []);

  const refresh = useCallback(async () => {
    try {
      setStatus(await api.system());
      setPending((await api.approvals()).length);
    } catch {
      /* shown on the individual pages */
    }
  }, []);

  useEffect(() => {
    if (!session) return;
    void refresh();
    const channel = supabase.channel("approvals-count")
      .on("postgres_changes", { event: "*", schema: "public", table: "approvals" }, () => void refresh())
      .subscribe();
    return () => void supabase.removeChannel(channel);
  }, [session, refresh]);

  if (!ready) return null;
  if (!session) return <Login />;
  if (mfaNeeded) {
    return (
      <div className="center"><Card className="login">
        <MfaPrompt onVerified={() => { setMfaNeeded(false); void refresh(); }} />
      </Card></div>
    );
  }

  const needMfa = () => setMfaNeeded(true);
  return (
    <div className="shell">
      <nav className="sidebar" aria-label="main">
        <div className="brand">DealPilot</div>
        {PAGES.map((item) => (
          <button key={item.id} type="button" className={`nav-item${page === item.id ? " active" : ""}`}
            aria-current={page === item.id ? "page" : undefined} onClick={() => setPage(item.id)}>
            <span aria-hidden="true">{item.icon}</span>{tr(item.id)}
            {item.id === "approvals" && pending > 0 && <span className="count">{pending}</span>}
          </button>
        ))}
      </nav>
      <main className="main">
        <div className="topbar">
          <h1>{tr(page)}</h1>
          {status && <span className={`badge ${status.mode === "live" ? "mint" : "amber"}`}>{tr(status.mode === "live" ? "live" : "sandbox")}</span>}
        </div>
        {status?.kill_switch && <div className="banner red" role="alert">■ {tr("killSwitchActive")}</div>}
        {page === "dashboard" && <Dashboard />}
        {page === "deals" && <Deals onNeedMfa={needMfa} />}
        {page === "approvals" && <Approvals onNeedMfa={needMfa} onChanged={() => void refresh()} />}
        {page === "projects" && <Projects onNeedMfa={needMfa} />}
        {page === "settings" && <Settings status={status} onChanged={() => void refresh()} onNeedMfa={needMfa} />}
      </main>
    </div>
  );
}
