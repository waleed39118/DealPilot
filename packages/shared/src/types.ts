/** Types mirroring the backend API and the realtime tables. */
export type Language = "ar" | "en";
export type Channel = "email" | "whatsapp" | "voice" | "fax";
export type Role = "owner" | "approver" | "viewer";
export type Severity = "info" | "success" | "warning" | "critical";
export type Verdict = "allow" | "defer" | "require_approval" | "deny";

export const DEAL_STAGES = [
  "new", "researched", "disqualified", "qualified", "pending_first_approval", "contacted",
  "follow_up", "dormant", "engaged", "negotiating", "awaiting_approval", "human_takeover",
  "contract_sent", "won", "lost", "opted_out",
] as const;
export type DealStage = (typeof DEAL_STAGES)[number];

export const OPEN_STAGES: ReadonlySet<DealStage> = new Set<DealStage>([
  "qualified", "pending_first_approval", "contacted", "follow_up", "engaged", "negotiating",
  "awaiting_approval", "human_takeover", "contract_sent",
]);

export interface ActivityEvent {
  id: string;
  tenant_id: string | null;
  project_id: string | null;
  deal_id: string | null;
  type: string;
  severity: Severity;
  code: string;
  summary: string;
  params: Record<string, string | number | boolean>;
  push: boolean;
  occurred_at: string;
}

export interface DealRow {
  id: string;
  project_id: string;
  prospect_id: string;
  stage: DealStage;
  match_score: number | null;
  agreed_price: number | null;
  currency: string | null;
  updated_at: string;
}

export interface IncidentRow {
  id: string;
  cause: string;
  summary: string;
  severity: Severity;
  status: "open" | "mitigated" | "resolved";
  requires_user_action: boolean;
  occurrences: number;
  last_seen: string;
}

export interface ProposedAction {
  kind: string;
  action_id: string;
  deal_id: string;
  rationale: string;
  body?: string;
  subject?: string | null;
  channel?: Channel;
  price?: string;
  amount?: string;
  currency?: string;
  payment_term?: string;
  binding?: boolean;
  question?: string;
  to_stage?: DealStage;
}

export interface Approval {
  id: string;
  deal_id: string;
  action: ProposedAction;
  reason_codes: string[];
  created_at: string;
  expires_at: string;
}

export interface Outcome {
  verdict: Verdict;
  stage: DealStage;
  reasons: string[];
  approval_id: string | null;
  not_before: string | null;
}

export interface Message {
  id: string;
  direction: "inbound" | "outbound";
  channel: Channel;
  subject: string | null;
  body: string;
  created_at: string;
}

export interface DealDetail {
  id: string;
  stage: DealStage;
  project_id: string;
  prospect_name: string;
  company_name: string;
  country: string;
  language: Language;
  agreed_price: string | null;
  currency: string | null;
  version: number;
  messages: Message[];
  transitions: { from: DealStage; to: DealStage; actor: string; reason: string; at: string }[];
}

export interface SystemStatus {
  mode: "sandbox" | "live";
  kill_switch: boolean;
  language_model: string[];
  role: Role;
  mfa: boolean;
}

export interface ProjectSummary {
  id: string;
  name: string;
  status: "draft" | "active" | "paused" | "archived";
  created_at: string;
}

export interface DealSummary {
  id: string;
  project_id: string;
  stage: DealStage;
  match_score: number | null;
  agreed_price: string | null;
  currency: string | null;
  updated_at: string;
  prospect_name: string;
  company_name: string;
  country: string;
}
