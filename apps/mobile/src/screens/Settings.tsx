import { ApiError, colors, type SystemStatus } from "@dealpilot/shared";
import { useState } from "react";
import { ScrollView, StyleSheet, Text } from "react-native";

import { Badge, Button, Card } from "../components/ui";
import { api, supabase } from "../lib/clients";
import { useI18n } from "../lib/i18n";

export function Settings({ status, onChanged, onNeedMfa }:
  { status: SystemStatus | null; onChanged: () => void; onNeedMfa: () => void }) {
  const { tr, language, setLanguage } = useI18n();
  const [error, setError] = useState<string | null>(null);

  async function toggle(active: boolean) {
    try {
      await api.setKillSwitch(active);
      onChanged();
    } catch (exc) {
      if (exc instanceof ApiError && exc.needsMfa) return onNeedMfa();
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }

  return (
    <ScrollView contentContainerStyle={{ padding: 16, gap: 12 }}>
      <Card>
        <Text style={styles.title}>{tr("language")}</Text>
        <Button variant={language === "ar" ? "primary" : "ghost"} label="العربية" onPress={() => setLanguage("ar")} />
        <Button variant={language === "en" ? "primary" : "ghost"} label="English" onPress={() => setLanguage("en")} />
      </Card>
      {status && (
        <Card>
          <Badge label={tr(status.mode === "live" ? "live" : "sandbox")} tone={status.mode === "live" ? "mint" : "amber"} />
          {status.kill_switch
            ? <Button variant="success" label={`▶ ${tr("killSwitchOff")}`} onPress={() => void toggle(false)} />
            : <Button variant="danger" label={`■ ${tr("killSwitchOn")}`} onPress={() => void toggle(true)} />}
          {error && <Text style={{ color: colors.red }}>{error}</Text>}
        </Card>
      )}
      <Button variant="ghost" label={tr("signOut")} onPress={() => void supabase.auth.signOut()} />
    </ScrollView>
  );
}

const styles = StyleSheet.create({ title: { fontSize: 18, fontWeight: "700", color: colors.ink } });
