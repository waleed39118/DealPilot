import { dir, t, type Language, type MessageKey } from "@dealpilot/shared";
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

interface I18n {
  language: Language;
  setLanguage: (language: Language) => void;
  tr: (key: MessageKey) => string;
}

const Context = createContext<I18n | null>(null);

function stored(): Language {
  try {
    return localStorage.getItem("language") === "en" ? "en" : "ar";
  } catch {
    return "ar";
  }
}

export function I18nProvider({ children }: { children: ReactNode }) {
  const [language, setLanguage] = useState<Language>(stored);
  useEffect(() => {
    document.documentElement.lang = language;
    document.documentElement.dir = dir(language);
    try {
      localStorage.setItem("language", language);
    } catch {
      /* storage unavailable: keep the in-memory choice */
    }
  }, [language]);
  const value = useMemo(() => ({ language, setLanguage, tr: (key: MessageKey) => t(language, key) }), [language]);
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

export function useI18n(): I18n {
  const value = useContext(Context);
  if (!value) throw new Error("I18nProvider missing");
  return value;
}
