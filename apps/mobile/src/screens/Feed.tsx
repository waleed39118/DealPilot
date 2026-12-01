import { colors, describeEvent, severityColor, type ActivityEvent } from "@dealpilot/shared";
import { useEffect, useState } from "react";
import { FlatList, StyleSheet, Text, View } from "react-native";

import { supabase } from "../lib/clients";
import { useI18n } from "../lib/i18n";

const dotColor = { sky: colors.sky, mint: colors.mint, amber: colors.amber, red: colors.red };

export function Feed() {
  const { language, tr } = useI18n();
  const [events, setEvents] = useState<ActivityEvent[]>([]);

  useEffect(() => {
    void supabase.from("activity_events").select("*").order("occurred_at", { ascending: false }).limit(50)
      .then(({ data }) => data && setEvents(data as ActivityEvent[]));
    const channel = supabase.channel("mobile-feed")
      .on("postgres_changes", { event: "INSERT", schema: "public", table: "activity_events" },
        (payload) => setEvents((current) => [payload.new as ActivityEvent, ...current].slice(0, 50)))
      .subscribe();
    return () => void supabase.removeChannel(channel);
  }, []);

  return (
    <FlatList
      data={events}
      keyExtractor={(event) => event.id}
      contentContainerStyle={{ padding: 16, gap: 10 }}
      ListEmptyComponent={<Text style={styles.muted}>{tr("noItems")}</Text>}
      renderItem={({ item }) => (
        <View style={styles.item} accessible accessibilityLabel={describeEvent(item, language)}>
          <View style={[styles.dot, { backgroundColor: dotColor[severityColor(item.severity)] }]} />
          <View style={{ flex: 1 }}>
            <Text style={styles.text}>{describeEvent(item, language)}</Text>
            <Text style={styles.muted}>{new Date(item.occurred_at).toLocaleString(language === "ar" ? "ar-SA" : "en-GB")}</Text>
          </View>
        </View>
      )}
    />
  );
}

const styles = StyleSheet.create({
  item: { flexDirection: "row", gap: 12, backgroundColor: colors.white, borderRadius: 14, padding: 14, borderWidth: 1, borderColor: colors.line },
  dot: { width: 12, height: 12, borderRadius: 6, marginTop: 5 },
  text: { color: colors.ink, fontSize: 16 },
  muted: { color: colors.inkSoft, fontSize: 13 },
});
