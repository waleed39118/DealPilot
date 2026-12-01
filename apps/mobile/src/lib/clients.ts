import { createApi } from "@dealpilot/shared";
import { createClient } from "@supabase/supabase-js";
import Constants from "expo-constants";
import * as SecureStore from "expo-secure-store";

const extra = (Constants.expoConfig?.extra ?? {}) as Record<string, string>;

function required(name: string): string {
  const value = extra[name];
  if (!value) throw new Error(`app.json → expo.extra.${name} is not set`);
  return value;
}

/** Session tokens live in the OS keychain / keystore, never in plain storage. */
const secureStorage = {
  getItem: (key: string) => SecureStore.getItemAsync(key),
  setItem: (key: string, value: string) => SecureStore.setItemAsync(key, value),
  removeItem: (key: string) => SecureStore.deleteItemAsync(key),
};

export const supabase = createClient(required("supabaseUrl"), required("supabaseAnonKey"), {
  auth: { storage: secureStorage, persistSession: true, autoRefreshToken: true, detectSessionInUrl: false },
});

export const api = createApi({
  baseUrl: required("apiUrl"),
  getToken: async () => (await supabase.auth.getSession()).data.session?.access_token ?? null,
});
