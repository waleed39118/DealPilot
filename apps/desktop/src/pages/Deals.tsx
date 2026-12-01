import { ApiError, type DealDetail, type DealSummary } from "@dealpilot/shared";
import { useState } from "react";

import { Button, Card, Feedback, StageBadge } from "../components/ui";
import { api } from "../lib/clients";
import { useI18n } from "../lib/i18n";
import { useAsync } from "../lib/useAsync";

export function Deals({ onNeedMfa }: { onNeedMfa: () => void }) {
  const { tr, language } = useI18n();
  const deals = useAsync(() => api.deals());
  const [selected, setSelected] = useState<string | null>(null);

  if (selected) return <DealView id={selected} onBack={() => setSelected(null)} onNeedMfa={onNeedMfa} />;
  const list: DealSummary[] = deals.data ?? [];
  return (
    <Card title={tr("deals")}>
      <Feedback loading={deals.loading} error={deals.error} empty={!list.length}
        emptyText={tr("noItems")} loadingText={tr("loading")} />
      {list.length > 0 && (
        <table>
          <tbody>
            {list.map((deal) => (
              <tr key={deal.id} className="clickable" tabIndex={0} onClick={() => setSelected(deal.id)}
                onKeyDown={(e) => e.key === "Enter" && setSelected(deal.id)}>
                <td><strong>{deal.company_name}</strong><div className="muted">{deal.prospect_name}</div></td>
                <td>{deal.country}</td>
                <td><StageBadge stage={deal.stage} language={language} /></td>
                <td className="muted">{deal.match_score ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
}

function DealView({ id, onBack, onNeedMfa }: { id: string; onBack: () => void; onNeedMfa: () => void }) {
  const { tr, language } = useI18n();
  const deal = useAsync<DealDetail>(() => api.deal(id), [id]);
  const [text, setText] = useState("");
  const [notice, setNotice] = useState<string | null>(null);

  async function run(action: () => Promise<unknown>) {
    try {
      await action();
      setNotice(null);
      await deal.reload();
    } catch (exc) {
      if (exc instanceof ApiError && exc.needsMfa) return onNeedMfa();
      setNotice(exc instanceof Error ? exc.message : String(exc));
    }
  }

  const d = deal.data;
  return (
    <div className="stack">
      <div className="row"><Button variant="ghost" onClick={onBack}>←</Button></div>
      <Feedback loading={deal.loading} error={deal.error} empty={false} emptyText="" loadingText={tr("loading")} />
      {d && (
        <>
          <Card>
            <div className="row">
              <div style={{ flex: 1 }}>
                <h2 style={{ margin: 0 }}>{d.company_name}</h2>
                <span className="muted">{d.prospect_name} · {d.country}</span>
              </div>
              <StageBadge stage={d.stage} language={language} />
              {d.stage === "human_takeover" ? (
                <Button variant="success" big onClick={() => void run(() => api.release(id, "negotiating"))}>{tr("release")}</Button>
              ) : (
                <Button variant="ghost" big onClick={() => void run(() => api.takeOver(id))}>{tr("takeOver")}</Button>
              )}
              {d.stage === "contract_sent" && (
                <Button variant="success" big onClick={() => void run(() => api.markWon(id))}>{tr("markWon")}</Button>
              )}
            </div>
          </Card>
          <Card title={tr("conversation")}>
            <div className="stack">
              {d.messages.map((m) => (
                <div key={m.id} className={`bubble ${m.direction === "outbound" ? "out" : "in"}`}>
                  {m.subject && <strong>{m.subject}{"\n"}</strong>}
                  {m.body}
                </div>
              ))}
              <label className="field">
                <textarea placeholder={tr("messagePlaceholder")} value={text} onChange={(e) => setText(e.target.value)} />
              </label>
              {notice && <p className="error" role="alert">{notice}</p>}
              <div className="row">
                <Button big disabled={!text.trim()} onClick={() => void run(async () => {
                  const outcome = await api.sendMessage(id, { channel: "email", language: d.language, body: text.trim() });
                  if (outcome.verdict !== "allow") setNotice(outcome.reasons.join(", "));
                  else setText("");
                })}>{tr("send")}</Button>
              </div>
            </div>
          </Card>
          <Card title={tr("history")}>
            <ul className="feed">
              {d.transitions.map((t) => (
                <li key={t.at + t.to}><span className="dot sky" /><span>{t.from} → {t.to} · {t.reason}</span>
                  <time>{new Date(t.at).toLocaleString()}</time></li>
              ))}
            </ul>
          </Card>
        </>
      )}
    </div>
  );
}
