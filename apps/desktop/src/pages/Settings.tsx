import { ApiError, type SystemStatus } from "@dealpilot/shared";
import { useState } from "react";

import { Button, Card } from "../components/ui";
import { api, supabase } from "../lib/clients";
import { useI18n } from "../lib/i18n";

export function Settings({ status, onChanged, onNeedMfa }:
  { status: SystemStatus | null; onChanged: () => void; onNeedMfa: () => void }) {
  const { tr, language, setLanguage } = useI18n();
  const [error, setError] = useState<string | null>(null);

  async function toggle(active: boolean) {
    try {
      await api.setKillSwitch(active);
      setError(null);
      onChanged();
    } catch (exc) {
      if (exc instanceof ApiError && exc.needsMfa) return onNeedMfa();
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }

  return (
    <div className="stack">
      <Card title={tr("language")}>
        <div className="row">
          <Button variant={language === "ar" ? "primary" : "ghost"} onClick={() => setLanguage("ar")}>العربية</Button>
          <Button variant={language === "en" ? "primary" : "ghost"} onClick={() => setLanguage("en")}>English</Button>
        </div>
      </Card>
      {status && (
        <Card title={tr("systemHealth")}>
          <div className="stack">
            <span className={`badge ${status.mode === "live" ? "mint" : "amber"}`}>{tr(status.mode === "live" ? "live" : "sandbox")}</span>
            {status.kill_switch ? (
              <Button big variant="success" onClick={() => void toggle(false)}>▶ {tr("killSwitchOff")}</Button>
            ) : (
              <Button big variant="danger" onClick={() => void toggle(true)}>■ {tr("killSwitchOn")}</Button>
            )}
            {error && <p className="error" role="alert">{error}</p>}
          </div>
        </Card>
      )}
      <Card><Button variant="ghost" onClick={() => void supabase.auth.signOut()}>{tr("signOut")}</Button></Card>
    </div>
  );
}
