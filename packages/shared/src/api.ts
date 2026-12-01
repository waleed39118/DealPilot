import type { Approval, Channel, DealDetail, DealSummary, DealStage, Language, Outcome, ProjectSummary, SystemStatus } from "./types";

export class ApiError extends Error {
  constructor(public readonly status: number, message: string) {
    super(message);
  }
  get needsMfa(): boolean {
    return this.status === 403 && /two-factor/i.test(this.message);
  }
}

export interface ApiOptions {
  baseUrl: string;
  /** Returns the current Supabase access token (refreshed by the auth client). */
  getToken: () => Promise<string | null>;
  tenantId?: string;
}

export function createApi(options: ApiOptions) {
  const base = options.baseUrl.replace(/\/$/, "");

  async function call<T>(method: "GET" | "POST", path: string, body?: unknown): Promise<T> {
    const token = await options.getToken();
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (token) headers.Authorization = `Bearer ${token}`;
    if (options.tenantId) headers["X-Tenant-Id"] = options.tenantId;
    const init: RequestInit = { method, headers };
    if (body !== undefined) init.body = JSON.stringify(body);
    const response = await fetch(`${base}${path}`, init);
    if (!response.ok) {
      let message = response.statusText;
      try {
        const data = (await response.json()) as { detail?: string; message?: string };
        message = data.detail ?? data.message ?? message;
      } catch {
        /* keep the status text */
      }
      throw new ApiError(response.status, message);
    }
    return (response.status === 204 ? undefined : await response.json()) as T;
  }

  return {
    system: () => call<SystemStatus>("GET", "/v1/system"),
    setKillSwitch: (active: boolean) => call<{ kill_switch: boolean }>("POST", "/v1/system/kill-switch", { active }),
    projects: () => call<ProjectSummary[]>("GET", "/v1/projects"),
    createProject: (brief: unknown, policy: unknown) =>
      call<{ id: string; status: string }>("POST", "/v1/projects", { brief, policy }),
    activateProject: (id: string, regions: string[] = []) =>
      call<{ id: string }>("POST", `/v1/projects/${id}/activate`, { regions }),
    pauseProject: (id: string) => call<{ id: string }>("POST", `/v1/projects/${id}/pause`),
    deals: (projectId?: string) =>
      call<DealSummary[]>("GET", projectId ? `/v1/deals?project_id=${projectId}` : "/v1/deals"),
    deal: (id: string) => call<DealDetail>("GET", `/v1/deals/${id}`),
    takeOver: (id: string) => call<{ stage: DealStage }>("POST", `/v1/deals/${id}/takeover`),
    release: (id: string, toStage: DealStage) =>
      call<{ stage: DealStage }>("POST", `/v1/deals/${id}/release`, { to_stage: toStage }),
    sendMessage: (id: string, message: { channel: Channel; language: Language; subject?: string; body: string }) =>
      call<Outcome>("POST", `/v1/deals/${id}/messages`, message),
    proposeContract: (id: string, price: string, paymentTerm: string) =>
      call<Outcome>("POST", `/v1/deals/${id}/contract`, { price, payment_term: paymentTerm }),
    markWon: (id: string) => call<Outcome>("POST", `/v1/deals/${id}/won`),
    approvals: () => call<Approval[]>("GET", "/v1/approvals"),
    decide: (id: string, approve: boolean, note?: string, replacement?: Record<string, unknown>) =>
      call<Outcome>("POST", `/v1/approvals/${id}/decision`, { approve, note, replacement }),
    registerPushToken: (token: string, platform: "ios" | "android") =>
      call<{ status: string }>("POST", "/v1/push-tokens", { token, platform }),
  };
}

export type Api = ReturnType<typeof createApi>;
