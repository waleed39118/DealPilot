import { actionLabel, ApiError, colors, reasonLabel, type Approval } from "@dealpilot/shared";
import { useCallback, useEffect, useState } from "react";
import { FlatList, RefreshControl, StyleSheet, Text, TextInput, View } from "react-native";

import { Badge, Button, Card } from "../components/ui";
import { api } from "../lib/clients";
import { useI18n } from "../lib/i18n";

export function Approvals({ onNeedMfa }: { onNeedMfa: () => void }) {
  const { tr, language } = useI18n();
  const [items, setItems] = useState<Approval[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setItems(await api.approvals());
      setError(null);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => void load(), [load]);

  async function decide(id: string, approve: boolean, note: string) {
    try {
      await api.decide(id, approve, note || undefined);
      await load();
    } catch (exc) {
      if (exc instanceof ApiError && exc.needsMfa) return onNeedMfa();
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }

  return (
    <FlatList
      data={items}
      keyExtractor={(item) => item.id}
      refreshControl={<RefreshControl refreshing={loading} onRefresh={() => void load()} />}
      contentContainerStyle={{ padding: 16, gap: 12 }}
      ListHeaderComponent={error ? <Text style={styles.error}>{error}</Text> : null}
      ListEmptyComponent={<Text style={styles.muted}>{tr("noItems")}</Text>}
      renderItem={({ item }) => <ApprovalItem item={item} language={language} onDecide={decide} />}
    />
  );
}

function ApprovalItem({ item, language, onDecide }:
  { item: Approval; language: "ar" | "en"; onDecide: (id: string, approve: boolean, note: string) => Promise<void> }) {
  const { tr } = useI18n();
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const run = async (approve: boolean) => {
    setBusy(true);
    await onDecide(item.id, approve, note);
    setBusy(false);
  };
  const amount = item.action.price ?? item.action.amount;
  return (
    <Card>
      <Text style={styles.title}>{actionLabel(language, item.action.kind)}</Text>
      <View style={styles.badges}>
        {item.reason_codes.map((code) => <Badge key={code} label={reasonLabel(language, code)} tone="amber" />)}
      </View>
      {amount && <Text style={styles.amount}>{amount} {item.action.currency}</Text>}
      {item.action.body && <Text style={styles.body}>{item.action.body}</Text>}
      <TextInput style={styles.input} placeholder={tr("note")} value={note} onChangeText={setNote} />
      <Button variant="success" label={`✓ ${tr("approve")}`} busy={busy} onPress={() => void run(true)} />
      <Button variant="danger" label={`✕ ${tr("reject")}`} disabled={busy} onPress={() => void run(false)} />
    </Card>
  );
}

const styles = StyleSheet.create({
  title: { fontSize: 18, fontWeight: "700", color: colors.ink },
  badges: { flexDirection: "row", flexWrap: "wrap", gap: 6 },
  amount: { fontSize: 28, fontWeight: "800", color: colors.ink },
  body: { color: colors.ink, fontSize: 15, backgroundColor: colors.skyLight, padding: 10, borderRadius: 10 },
  input: { minHeight: 48, borderWidth: 1, borderColor: colors.line, borderRadius: 12, paddingHorizontal: 12 },
  muted: { color: colors.inkSoft, textAlign: "center", marginTop: 40 },
  error: { color: colors.red },
});
