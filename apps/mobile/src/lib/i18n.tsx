import { dir, t, type Language, type MessageKey } from "@dealpilot/shared";
import * as SecureStore from "expo-secure-store";
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

interface I18n {
  language: Language;
  direction: "rtl" | "ltr";
  setLanguage: (language: Language) => void;
  tr: (key: MessageKey) => string;
}

const Context = createContext<I18n | null>(null);

export function I18nProvider({ children }: { children: ReactNode }) {
  const [language, setLanguage] = useState<Language>("ar");
  useEffect(() => {
    void SecureStore.getItemAsync("language").then((value) => value === "en" && setLanguage("en"));
  }, []);
  const value = useMemo<I18n>(() => ({
    language,
    direction: dir(language),
    setLanguage: (next) => {
      setLanguage(next);
      void SecureStore.setItemAsync("language", next);
    },
    tr: (key) => t(language, key),
  }), [language]);
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

export function useI18n(): I18n {
  const value = useContext(Context);
  if (!value) throw new Error("I18nProvider missing");
  return value;
}
