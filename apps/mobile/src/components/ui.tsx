import { colors, minTarget, radius } from "@dealpilot/shared";
import type { ReactNode } from "react";
import { ActivityIndicator, Pressable, StyleSheet, Text, View, type ViewStyle } from "react-native";

type Variant = "primary" | "success" | "danger" | "ghost";
const background: Record<Variant, string> = {
  primary: colors.sky, success: colors.mint, danger: colors.red, ghost: colors.white,
};

export function Button({ label, onPress, variant = "primary", disabled = false, busy = false }:
  { label: string; onPress: () => void; variant?: Variant; disabled?: boolean; busy?: boolean }) {
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ disabled: disabled || busy }}
      disabled={disabled || busy}
      onPress={onPress}
      style={({ pressed }) => [
        styles.button,
        { backgroundColor: background[variant], opacity: disabled ? 0.5 : pressed ? 0.85 : 1 },
        variant === "ghost" && styles.ghost,
      ]}>
      {busy ? <ActivityIndicator color={variant === "ghost" ? colors.sky : colors.white} />
        : <Text style={[styles.label, variant === "ghost" && { color: colors.skyDark }]}>{label}</Text>}
    </Pressable>
  );
}

export function Card({ children, style }: { children: ReactNode; style?: ViewStyle }) {
  return <View style={[styles.card, style]}>{children}</View>;
}

export function Badge({ label, tone }: { label: string; tone: "sky" | "mint" | "amber" | "red" }) {
  const palette = {
    sky: [colors.skyLight, colors.skyDark], mint: [colors.mintLight, colors.mintDark],
    amber: [colors.amberLight, "#92400E"], red: [colors.redLight, colors.red],
  }[tone];
  return <Text style={[styles.badge, { backgroundColor: palette[0], color: palette[1] }]}>{label}</Text>;
}

const styles = StyleSheet.create({
  button: { minHeight: minTarget + 8, borderRadius: radius.md, alignItems: "center", justifyContent: "center", paddingHorizontal: 20 },
  ghost: { borderWidth: 2, borderColor: colors.sky },
  label: { color: colors.white, fontSize: 18, fontWeight: "700" },
  card: { backgroundColor: colors.white, borderRadius: radius.lg, padding: 16, borderWidth: 1, borderColor: colors.line, gap: 10 },
  badge: { alignSelf: "flex-start", borderRadius: radius.pill, paddingHorizontal: 12, paddingVertical: 4, fontSize: 13, fontWeight: "700", overflow: "hidden" },
});
