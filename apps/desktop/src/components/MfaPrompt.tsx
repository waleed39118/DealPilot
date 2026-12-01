import { useEffect, useState } from "react";

import { supabase } from "../lib/clients";
import { useI18n } from "../lib/i18n";
import { Button } from "./ui";

/**
 * Upgrades the session to two-factor (aal2). Enrolls a TOTP factor the first time
 * (shows the QR code), otherwise challenges the existing factor.
 */
export function MfaPrompt({ onVerified }: { onVerified: () => void }) {
  const { tr } = useI18n();
  const [factorId, setFactorId] = useState<string | null>(null);
  const [qr, setQr] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    void (async () => {
      const { data, error: listError } = await supabase.auth.mfa.listFactors();
      if (listError) return setError(listError.message);
      const verified = data.totp.find((factor) => factor.status === "verified");
      if (verified) return setFactorId(verified.id);
      const { data: enrolled, error: enrollError } = await supabase.auth.mfa.enroll({ factorType: "totp" });
      if (enrollError) return setError(enrollError.message);
      setFactorId(enrolled.id);
      if (enrolled.type === "totp") setQr(enrolled.totp.qr_code);
    })();
  }, []);

  async function verify() {
    if (!factorId) return;
    setBusy(true);
    const { error: verifyError } = await supabase.auth.mfa.challengeAndVerify({ factorId, code: code.trim() });
    setBusy(false);
    if (verifyError) return setError(verifyError.message);
    onVerified();
  }

  return (
    <div className="stack">
      <h2>{tr("mfaTitle")}</h2>
      {qr && (
        <>
          <p className="muted">{tr("mfaEnroll")}</p>
          <img src={qr} alt="QR" width={180} height={180} />
        </>
      )}
      <label className="field">
        {tr("mfaCode")}
        <input inputMode="numeric" autoComplete="one-time-code" maxLength={6} value={code}
          onChange={(event) => setCode(event.target.value.replace(/\D/g, ""))} />
      </label>
      {error && <p className="error" role="alert">{error}</p>}
      <Button big onClick={() => void verify()} disabled={busy || code.length !== 6 || !factorId}>{tr("verify")}</Button>
    </div>
  );
}
