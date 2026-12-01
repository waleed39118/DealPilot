import { colors } from "@dealpilot/shared";
import { useEffect, useState } from "react";
import { StyleSheet, Text, TextInput, View } from "react-native";

import { Button, Card } from "../components/ui";
import { supabase } from "../lib/clients";
import { useI18n } from "../lib/i18n";

/** Raises the session to two-factor (aal2); first use enrolls a TOTP factor (secret shown for manual entry). */
export function Mfa({ onVerified, onCancel }: { onVerified: () => void; onCancel: () => void }) {
  const { tr, direction } = useI18n();
  const [factorId, setFactorId] = useState<string | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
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
      if (enrolled.type === "totp") setSecret(enrolled.totp.secret);
    })();
  }, []);

  async function verify() {
    if (!factorId) return;
    setBusy(true);
    const { error: verifyError } = await supabase.auth.mfa.challengeAndVerify({ factorId, code });
    setBusy(false);
    if (verifyError) return setError(verifyError.message);
    onVerified();
  }

  return (
    <View style={[styles.screen, { direction }]}>
      <Card>
        <Text style={styles.title}>{tr("mfaTitle")}</Text>
        {secret && <><Text>{tr("mfaEnroll")}</Text><Text selectable style={styles.secret}>{secret}</Text></>}
        <TextInput style={styles.input} keyboardType="number-pad" maxLength={6} textContentType="oneTimeCode"
          placeholder={tr("mfaCode")} value={code} onChangeText={(v) => setCode(v.replace(/\D/g, ""))} />
        {error && <Text style={styles.error} accessibilityRole="alert">{error}</Text>}
        <Button label={tr("verify")} onPress={() => void verify()} busy={busy} disabled={code.length !== 6 || !factorId} />
        <Button variant="ghost" label="✕" onPress={onCancel} />
      </Card>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, justifyContent: "center", padding: 20, backgroundColor: colors.canvas },
  title: { fontSize: 22, fontWeight: "700", color: colors.ink },
  secret: { fontFamily: "monospace", fontSize: 16, backgroundColor: colors.skyLight, padding: 10, borderRadius: 8 },
  input: { minHeight: 52, borderWidth: 1, borderColor: colors.line, borderRadius: 12, paddingHorizontal: 14, fontSize: 20, letterSpacing: 6, textAlign: "center" },
  error: { color: colors.red },
});
