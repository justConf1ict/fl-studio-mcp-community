import type { ThemeId } from "../types/plugin";

export interface PastelPalette {
  id: ThemeId;
  label: string;
  accent: string;
  accentSoft: string;
  accentMid: string;
  accentDeep: string;
  accentGlow: string;
  laneTint: string;
  waveDry: string;
  waveWet: string;
  waveFillTop: string;
  waveFillBottom: string;
}

export const PALETTES: Record<ThemeId, PastelPalette> = {
  peach: {
    id: "peach",
    label: "Peach",
    accent: "#EE8663",
    accentSoft: "#FDECE4",
    accentMid: "#F7C5B0",
    accentDeep: "#BA5838",
    accentGlow: "rgba(238, 134, 99, 0.28)",
    laneTint: "#FFF9F5",
    waveDry: "rgba(186, 152, 134, 0.34)",
    waveWet: "#E67954",
    waveFillTop: "rgba(238, 134, 99, 0.32)",
    waveFillBottom: "rgba(238, 134, 99, 0.02)"
  },
  mint: {
    id: "mint",
    label: "Mint",
    accent: "#46B392",
    accentSoft: "#E3F6EF",
    accentMid: "#AEE2D1",
    accentDeep: "#298066",
    accentGlow: "rgba(70, 179, 146, 0.26)",
    laneTint: "#F5FCF9",
    waveDry: "rgba(128, 166, 154, 0.34)",
    waveWet: "#3CA585",
    waveFillTop: "rgba(70, 179, 146, 0.30)",
    waveFillBottom: "rgba(70, 179, 146, 0.02)"
  },
  sky: {
    id: "sky",
    label: "Sky",
    accent: "#559EE2",
    accentSoft: "#E4F1FD",
    accentMid: "#B1D4F6",
    accentDeep: "#2E6EA9",
    accentGlow: "rgba(85, 158, 226, 0.28)",
    laneTint: "#F6FAFF",
    waveDry: "rgba(130, 156, 184, 0.34)",
    waveWet: "#4992D8",
    waveFillTop: "rgba(85, 158, 226, 0.30)",
    waveFillBottom: "rgba(85, 158, 226, 0.02)"
  },
  lavender: {
    id: "lavender",
    label: "Lavender",
    accent: "#947BE4",
    accentSoft: "#EFEAFD",
    accentMid: "#CBC0F5",
    accentDeep: "#674FB9",
    accentGlow: "rgba(148, 123, 228, 0.28)",
    laneTint: "#FAF7FF",
    waveDry: "rgba(155, 142, 184, 0.34)",
    waveWet: "#876CDD",
    waveFillTop: "rgba(148, 123, 228, 0.30)",
    waveFillBottom: "rgba(148, 123, 228, 0.02)"
  },
  butter: {
    id: "butter",
    label: "Butter",
    accent: "#DFA634",
    accentSoft: "#FCF2D9",
    accentMid: "#F1D48F",
    accentDeep: "#A67617",
    accentGlow: "rgba(223, 166, 52, 0.28)",
    laneTint: "#FFFDF6",
    waveDry: "rgba(176, 158, 122, 0.34)",
    waveWet: "#D49A28",
    waveFillTop: "rgba(223, 166, 52, 0.30)",
    waveFillBottom: "rgba(223, 166, 52, 0.02)"
  },
  rose: {
    id: "rose",
    label: "Rose",
    accent: "#E3789C",
    accentSoft: "#FCE8EF",
    accentMid: "#F3BDD0",
    accentDeep: "#B04A6E",
    accentGlow: "rgba(227, 120, 156, 0.28)",
    laneTint: "#FFF7FA",
    waveDry: "rgba(179, 138, 152, 0.34)",
    waveWet: "#DA6990",
    waveFillTop: "rgba(227, 120, 156, 0.30)",
    waveFillBottom: "rgba(227, 120, 156, 0.02)"
  }
};

export const THEME_ORDER: ThemeId[] = [
  "peach",
  "mint",
  "sky",
  "lavender",
  "butter",
  "rose"
];

export function resolvePalette(theme: string | undefined): PastelPalette {
  if (theme && theme in PALETTES) {
    return PALETTES[theme as ThemeId];
  }
  return PALETTES.peach;
}
