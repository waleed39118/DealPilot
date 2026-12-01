import { OPEN_STAGES, type DealSummary, type IncidentRow } from "@dealpilot/shared";

import { LiveFeed } from "../components/LiveFeed";
import { Card, Feedback, Kpi } from "../components/ui";
import { api, supabase } from "../lib/clients";
import { useI18n } from "../lib/i18n";
import { useAsync } from "../lib/useAsync";

export function Dashboard() {
  const { tr, language } = useI18n();
  const deals = useAsync(() => api.deals());
  const approvals = useAsync(() => api.approvals());
  const incidents = useAsync(async () => {
    const { data, error } = await supabase.from("incidents").select("*").neq("status", "resolved")
      .order("last_seen", { ascending: false });
    if (error) throw new Error(error.message);
    return (data ?? []) as IncidentRow[];
  });

  const list: DealSummary[] = deals.data ?? [];
  const active = list.filter((deal) => OPEN_STAGES.has(deal.stage)).length;
  const won = list.filter((deal) => deal.stage === "won");
  const value = won.reduce((sum, deal) => sum + Number(deal.agreed_price ?? 0), 0);
  const currency = won.find((deal) => deal.currency)?.currency ?? "";
  const number = (n: number) => n.toLocaleString(language === "ar" ? "ar-SA" : "en-US");

  return (
    <>
      <div className="grid kpis">
        <Kpi label={tr("activeDeals")} value={number(active)} tone="sky" />
        <Kpi label={tr("pendingApprovals")} value={number(approvals.data?.length ?? 0)} tone="amber" />
        <Kpi label={tr("wonDeals")} value={number(won.length)} tone="mint" />
        <Kpi label={tr("pipelineValue")} value={`${number(value)} ${currency}`} tone="mint" />
      </div>
      <div className="grid two">
        <Card title={tr("liveFeed")}><LiveFeed /></Card>
        <Card title={tr("systemHealth")}>
          <Feedback loading={incidents.loading} error={incidents.error} empty={false}
            emptyText="" loadingText={tr("loading")} />
          {incidents.data && incidents.data.length === 0 && <p className="badge mint">{tr("healthy")}</p>}
          {incidents.data && incidents.data.length > 0 && (
            <ul className="feed">
              {incidents.data.map((incident) => (
                <li key={incident.id}>
                  <span className={`dot ${incident.requires_user_action ? "red" : "amber"}`} />
                  <span>{incident.summary}</span>
                  <span className="badge amber">{incident.status}</span>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </>
  );
}
