import { ApiError, colors, stageLabel, type DealDetail, type DealSummary } from "@dealpilot/shared";
import { useCallback, useEffect, useState } from "react";
import { FlatList, Pressable, RefreshControl, ScrollView, StyleSheet, Text, TextInput, View } from "react-native";

import { Badge, Button, Card } from "../components/ui";
import { api } from "../lib/clients";
import { useI18n } from "../lib/i18n";

export function Deals({ onNeedMfa }: { onNeedMfa: () => void }) {
  const { language, tr } = useI18n();
  const [items, setItems] = useState<DealSummary[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setItems(await api.deals());
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => void load(), [load]);

  if (selected) return <Deal id={selected} onBack={() => { setSelected(null); void load(); }} onNeedMfa={onNeedMfa} />;
  return (
    <FlatList
      data={items}
      keyExtractor={(deal) => deal.id}
      refreshControl={<RefreshControl refreshing={loading} onRefresh={() => void load()} />}
      contentContainerStyle={{ padding: 16, gap: 10 }}
      ListEmptyComponent={<Text style={styles.muted}>{tr("noItems")}</Text>}
      renderItem={({ item }) => (
        <Pressable accessibilityRole="button" onPress={() => setSelected(item.id)}>
          <Card>
            <Text style={styles.title}>{item.company_name}</Text>
            <Text style={styles.muted}>{item.prospect_name} · {item.country}</Text>
            <Badge label={stageLabel(language, item.stage)} tone={item.stage === "won" ? "mint" : "sky"} />
          </Card>
        </Pressable>
      )}
    />
  );
}

function Deal({ id, onBack, onNeedMfa }: { id: string; onBack: () => void; onNeedMfa: () => void }) {
  const { language, tr } = useI18n();
  const [deal, setDeal] = useState<DealDetail | null>(null);
  const [text, setText] = useState("");
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => setDeal(await api.deal(id)), [id]);
  useEffect(() => void load(), [load]);

  async function run(action: () => Promise<unknown>) {
    try {
      await action();
      setNotice(null);
      await load();
    } catch (exc) {
      if (exc instanceof ApiError && exc.needsMfa) return onNeedMfa();
      setNotice(exc instanceof Error ? exc.message : String(exc));
    }
  }

  if (!deal) return <Text style={styles.muted}>{tr("loading")}</Text>;
  return (
    <ScrollView contentContainerStyle={{ padding: 16, gap: 12 }}>
      <Button variant="ghost" label="←" onPress={onBack} />
      <Card>
        <Text style={styles.title}>{deal.company_name}</Text>
        <Badge label={stageLabel(language, deal.stage)} tone="sky" />
        {deal.stage === "human_takeover"
          ? <Button variant="success" label={tr("release")} onPress={() => void run(() => api.release(id, "negotiating"))} />
          : <Button variant="ghost" label={tr("takeOver")} onPress={() => void run(() => api.takeOver(id))} />}
      </Card>
      {deal.messages.map((m) => (
        <View key={m.id} style={[styles.bubble, m.direction === "outbound" ? styles.out : styles.in]}>
          <Text style={styles.body}>{m.body}</Text>
        </View>
      ))}
      <TextInput style={styles.input} multiline placeholder={tr("messagePlaceholder")} value={text} onChangeText={setText} />
      {notice && <Text style={styles.error}>{notice}</Text>}
      <Button label={tr("send")} disabled={!text.trim()} onPress={() => void run(async () => {
        const outcome = await api.sendMessage(id, { channel: "email", language: deal.language, body: text.trim() });
        if (outcome.verdict !== "allow") setNotice(outcome.reasons.join(", "));
        else setText("");
      })} />
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  title: { fontSize: 18, fontWeight: "700", color: colors.ink },
  muted: { color: colors.inkSoft, textAlign: "center", marginTop: 8 },
  bubble: { padding: 12, borderRadius: 14, maxWidth: "85%" },
  out: { backgroundColor: colors.skyLight, alignSelf: "flex-start" },
  in: { backgroundColor: colors.mintLight, alignSelf: "flex-end" },
  body: { color: colors.ink, fontSize: 15 },
  input: { minHeight: 96, borderWidth: 1, borderColor: colors.line, borderRadius: 12, padding: 12, backgroundColor: colors.white, textAlignVertical: "top" },
  error: { color: colors.red },
});
