/** Design tokens: clean light theme — sky blue, mint green, pure white. */
export const colors = {
  sky: "#0EA5E9",
  skyDark: "#0369A1",
  skyLight: "#E0F2FE",
  mint: "#10B981",
  mintDark: "#047857",
  mintLight: "#D1FAE5",
  white: "#FFFFFF",
  canvas: "#F4FBFF",
  ink: "#0B3A53",
  inkSoft: "#476A7E",
  line: "#D6E9F5",
  amber: "#F59E0B",
  amberLight: "#FEF3C7",
  red: "#DC2626",
  redLight: "#FEE2E2",
} as const;

export const radius = { sm: 8, md: 12, lg: 16, pill: 999 } as const;
export const space = { xs: 4, sm: 8, md: 12, lg: 16, xl: 24, xxl: 32 } as const;
export const font = {
  family: "'IBM Plex Sans Arabic', 'Segoe UI', system-ui, sans-serif",
  size: { sm: 13, md: 15, lg: 18, xl: 24, xxl: 32 },
} as const;
/** Minimum touch/click target (WCAG 2.5.5). */
export const minTarget = 48;
