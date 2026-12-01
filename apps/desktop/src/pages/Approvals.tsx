import { actionLabel, ApiError, reasonLabel, type Approval } from "@dealpilot/shared";
import { useState } from "react";

import { Button, Card, Feedback } from "../components/ui";
import { api } from "../lib/clients";
import { useI18n } from "../lib/i18n";
import { useAsync } from "../lib/useAsync";

export function Approvals({ onNeedMfa, onChanged }: { onNeedMfa: () => void; onChanged: () => void }) {
  const { tr } = useI18n();
  const approvals = useAsync(() => api.approvals());
  const list: Approval[] = approvals.data ?? [];
  return (
    <div className="stack">
      <Feedback loading={approvals.loading} error={approvals.error} empty={!list.length}
        emptyText={tr("noItems")} loadingText={tr("loading")} />
      {list.map((approval) => (
        <ApprovalCard key={approval.id} approval={approval} onNeedMfa={onNeedMfa}
          onDone={() => { void approvals.reload(); onChanged(); }} />
      ))}
    </div>
  );
}

function ApprovalCard({ approval, onNeedMfa, onDone }: { approval: Approval; onNeedMfa: () => void; onDone: () => void }) {
  const { tr, language } = useI18n();
  const [note, setNote] = useState("");
  const [body, setBody] = useState(approval.action.body ?? "");
  const [error, setError] = useState<string | null>(null);
  const action = approval.action;
  const edited = action.kind === "send_message" && body.trim() !== (action.body ?? "").trim();

  async function decide(approve: boolean) {
    try {
      const replacement = approve && edited
        ? { kind: "send_message", rationale: "edited by the owner", channel: action.channel,
            language: language, subject: action.subject ?? null, body: body.trim(), is_first_contact: true }
        : undefined;
      await api.decide(approval.id, approve, note || undefined, replacement);
      onDone();
    } catch (exc) {
      if (exc instanceof ApiError && exc.needsMfa) return onNeedMfa();
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }

  return (
    <Card>
      <div className="stack">
        <div className="row">
          <strong style={{ flex: 1 }}>{actionLabel(language, action.kind)}</strong>
          {approval.reason_codes.map((code) => <span key={code} className="badge amber">{reasonLabel(language, code)}</span>)}
        </div>
        {(action.price ?? action.amount) && <p className="kpi"><span className="value">{action.price ?? action.amount} {action.currency}</span></p>}
        {action.kind === "send_message" && (
          <label className="field">{action.subject}
            <textarea value={body} onChange={(e) => setBody(e.target.value)} />
          </label>
        )}
        <p className="muted">{tr("why")}: {action.rationale}</p>
        <label className="field">{tr("note")}<input value={note} onChange={(e) => setNote(e.target.value)} /></label>
        {error && <p className="error" role="alert">{error}</p>}
        <div className="row">
          <Button variant="success" big onClick={() => void decide(true)}>✓ {tr("approve")}</Button>
          <Button variant="danger" big onClick={() => void decide(false)}>✕ {tr("reject")}</Button>
        </div>
      </div>
    </Card>
  );
}
