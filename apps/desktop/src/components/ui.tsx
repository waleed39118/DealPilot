import { severityColor, stageLabel, type ActivityEvent, type DealStage, type Language } from "@dealpilot/shared";
import type { ButtonHTMLAttributes, ReactNode } from "react";

type Variant = "primary" | "success" | "danger" | "ghost";

export function Button({ variant = "primary", big = false, className = "", ...props }:
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; big?: boolean }) {
  return <button type="button" className={`btn ${variant}${big ? " big" : ""} ${className}`} {...props} />;
}

export function Card({ title, children, className = "" }: { title?: string; children: ReactNode; className?: string }) {
  return (
    <section className={`card ${className}`}>
      {title && <h2>{title}</h2>}
      {children}
    </section>
  );
}

export function Kpi({ label, value, tone }: { label: string; value: string | number; tone: "sky" | "mint" | "amber" }) {
  return (
    <div className={`card kpi ${tone}`} role="status">
      <span className="value">{value}</span>
      <span className="label">{label}</span>
    </div>
  );
}

const stageTone = (stage: DealStage): "sky" | "mint" | "amber" | "red" =>
  stage === "won" ? "mint" : stage === "lost" || stage === "opted_out" || stage === "disqualified" ? "red"
    : stage === "awaiting_approval" || stage === "pending_first_approval" || stage === "human_takeover" ? "amber" : "sky";

export function StageBadge({ stage, language }: { stage: DealStage; language: Language }) {
  return <span className={`badge ${stageTone(stage)}`}>{stageLabel(language, stage)}</span>;
}

export function EventDot({ severity }: { severity: ActivityEvent["severity"] }) {
  return <span className={`dot ${severityColor(severity)}`} aria-hidden="true" />;
}

export function Feedback({ loading, error, empty, emptyText, loadingText }:
  { loading: boolean; error: string | null; empty: boolean; emptyText: string; loadingText: string }) {
  if (loading) return <p className="muted">{loadingText}</p>;
  if (error) return <p className="error" role="alert">{error}</p>;
  if (empty) return <p className="muted">{emptyText}</p>;
  return null;
}
