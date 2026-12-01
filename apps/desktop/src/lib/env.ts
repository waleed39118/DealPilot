function required(name: string, value: string | undefined): string {
  if (!value) throw new Error(`Missing ${name}; copy apps/desktop/.env.example to .env`);
  return value;
}

export const env = {
  supabaseUrl: required("VITE_SUPABASE_URL", import.meta.env.VITE_SUPABASE_URL as string | undefined),
  supabaseAnonKey: required("VITE_SUPABASE_ANON_KEY", import.meta.env.VITE_SUPABASE_ANON_KEY as string | undefined),
  apiUrl: required("VITE_API_URL", import.meta.env.VITE_API_URL as string | undefined),
};
