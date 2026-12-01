import { createApi } from "@dealpilot/shared";
import { createClient } from "@supabase/supabase-js";

import { env } from "./env";

export const supabase = createClient(env.supabaseUrl, env.supabaseAnonKey, {
  auth: { persistSession: true, autoRefreshToken: true },
});

export const api = createApi({
  baseUrl: env.apiUrl,
  getToken: async () => (await supabase.auth.getSession()).data.session?.access_token ?? null,
});
