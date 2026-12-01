import { colors } from "@dealpilot/shared";
import { useState } from "react";
import { StyleSheet, Text, TextInput, View } from "react-native";

import { Button, Card } from "../components/ui";
import { supabase } from "../lib/clients";
import { useI18n } from "../lib/i18n";

export function Login() {
  const { tr, direction, language, setLanguage } = useI18n();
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
    <View style={[styles.screen, { direction }]}>
      <Card>
        <Text style={styles.brand}>DealPilot</Text>
        <TextInput style={styles.input} placeholder={tr("email")} autoCapitalize="none" keyboardType="email-address"
          textContentType="username" value={email} onChangeText={setEmail} accessibilityLabel={tr("email")} />
        <TextInput style={styles.input} placeholder={tr("password")} secureTextEntry textContentType="password"
          value={password} onChangeText={setPassword} accessibilityLabel={tr("password")} />
        {error && <Text style={styles.error} accessibilityRole="alert">{error}</Text>}
        <Button label={tr("signIn")} onPress={() => void signIn()} busy={busy} disabled={!email || !password} />
        <Button variant="ghost" label={language === "ar" ? "English" : "العربية"}
          onPress={() => setLanguage(language === "ar" ? "en" : "ar")} />
      </Card>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, justifyContent: "center", padding: 20, backgroundColor: colors.canvas },
  brand: { fontSize: 28, fontWeight: "800", color: colors.skyDark, textAlign: "center", marginBottom: 8 },
  input: { minHeight: 52, borderWidth: 1, borderColor: colors.line, borderRadius: 12, paddingHorizontal: 14, fontSize: 16, backgroundColor: colors.white },
  error: { color: colors.red },
});
