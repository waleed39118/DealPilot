import { useState } from "react";

import { Button, Card } from "../components/ui";
import { supabase } from "../lib/clients";
import { useI18n } from "../lib/i18n";

export function Login() {
  const { tr, language, setLanguage } = useI18n();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function signIn() {
    setBusy(true);
    const { error: signInError } = await supabase.auth.signInWithPassword({ email: email.trim(), password });
    setBusy(false);
    if (signInError) setError(signInError.message);
  }

  return (
    <div className="center">
      <Card className="login">
        <div className="stack">
          <div className="row">
            <span className="brand" style={{ flex: 1 }}>DealPilot</span>
            <Button variant="ghost" onClick={() => setLanguage(language === "ar" ? "en" : "ar")}>
              {language === "ar" ? "English" : "العربية"}
            </Button>
          </div>
          <label className="field">{tr("email")}
            <input type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} />
          </label>
          <label className="field">{tr("password")}
            <input type="password" autoComplete="current-password" value={password}
              onChange={(e) => setPassword(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && void signIn()} />
          </label>
          {error && <p className="error" role="alert">{error}</p>}
          <Button big onClick={() => void signIn()} disabled={busy || !email || !password}>{tr("signIn")}</Button>
        </div>
      </Card>
    </div>
  );
}
