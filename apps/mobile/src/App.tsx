import { colors, type MessageKey, type SystemStatus } from "@dealpilot/shared";
import type { Session } from "@supabase/supabase-js";
import { StatusBar } from "expo-status-bar";
import { useCallback, useEffect, useState } from "react";
import { Pressable, SafeAreaView, StyleSheet, Text, View } from "react-native";

import { api, supabase } from "./lib/clients";
import { I18nProvider, useI18n } from "./lib/i18n";
import { registerForPush } from "./lib/push";
import { Approvals } from "./screens/Approvals";
import { Deals } from "./screens/Deals";
import { Feed } from "./screens/Feed";
import { Login } from "./screens/Login";
import { Mfa } from "./screens/Mfa";
import { Settings } from "./screens/Settings";

type Tab = "liveFeed" | "approvals" | "deals" | "settings";
const TABS: { id: Tab; icon: string }[] = [
  { id: "liveFeed", icon: "◉" }, { id: "approvals", icon: "✓" }, { id: "deals", icon: "⇄" }, { id: "settings", icon: "⚙" },
];

function Main() {
  const { tr, direction } = useI18n();
  const [session, setSession] = useState<Session | null>(null);
  const [ready, setReady] = useState(false);
  const [tab, setTab] = useState<Tab>("liveFeed");
  const [status, setStatus] = useState<SystemStatus | null>(null);
  const [mfa, setMfa] = useState(false);

  useEffect(() => {
    void supabase.auth.getSession().then(({ data }) => { setSession(data.session); setReady(true); });
    const { data } = supabase.auth.onAuthStateChange((_event, next) => setSession(next));
    return () => data.subscription.unsubscribe();
  }, []);

  const refresh = useCallback(async () => {
    try { setStatus(await api.system()); } catch { /* shown per screen */ }
  }, []);

  useEffect(() => {
    if (!session) return;
    void refresh();
    void registerForPush().catch(() => undefined);
  }, [session, refresh]);

  if (!ready) return null;
  if (!session) return <Login />;
  if (mfa) return <Mfa onVerified={() => { setMfa(false); void refresh(); }} onCancel={() => setMfa(false)} />;
  const needMfa = () => setMfa(true);

  return (
    <SafeAreaView style={[styles.root, { direction }]}>
      <View style={styles.header}>
        <Text style={styles.heading}>{tr(tab as MessageKey)}</Text>
        {status?.kill_switch && <Text style={styles.stopped}>■ {tr("killSwitchActive")}</Text>}
      </View>
      <View style={{ flex: 1 }}>
        {tab === "liveFeed" && <Feed />}
        {tab === "approvals" && <Approvals onNeedMfa={needMfa} />}
        {tab === "deals" && <Deals onNeedMfa={needMfa} />}
        {tab === "settings" && <Settings status={status} onChanged={() => void refresh()} onNeedMfa={needMfa} />}
      </View>
      <View style={styles.tabs} accessibilityRole="tablist">
        {TABS.map((item) => (
          <Pressable key={item.id} accessibilityRole="tab" accessibilityState={{ selected: tab === item.id }}
            style={[styles.tab, tab === item.id && styles.tabActive]} onPress={() => setTab(item.id)}>
            <Text style={[styles.tabIcon, tab === item.id && styles.tabTextActive]}>{item.icon}</Text>
            <Text style={[styles.tabText, tab === item.id && styles.tabTextActive]}>{tr(item.id as MessageKey)}</Text>
          </Pressable>
        ))}
      </View>
      <StatusBar style="dark" />
    </SafeAreaView>
  );
}

export function App() {
  return <I18nProvider><Main /></I18nProvider>;
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: colors.canvas },
  header: { paddingHorizontal: 16, paddingTop: 12, paddingBottom: 6, gap: 6 },
  heading: { fontSize: 26, fontWeight: "800", color: colors.ink },
  stopped: { backgroundColor: colors.redLight, color: colors.red, padding: 10, borderRadius: 10, fontWeight: "700", overflow: "hidden" },
  tabs: { flexDirection: "row", backgroundColor: colors.white, borderTopWidth: 1, borderTopColor: colors.line, paddingVertical: 6 },
  tab: { flex: 1, minHeight: 56, alignItems: "center", justifyContent: "center", borderRadius: 12, marginHorizontal: 4 },
  tabActive: { backgroundColor: colors.skyLight },
  tabIcon: { fontSize: 20, color: colors.inkSoft },
  tabText: { fontSize: 12, color: colors.inkSoft },
  tabTextActive: { color: colors.skyDark, fontWeight: "700" },
});
