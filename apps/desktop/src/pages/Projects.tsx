import { ApiError, type ProjectSummary } from "@dealpilot/shared";
import { useState } from "react";

import { Button, Card, Feedback } from "../components/ui";
import { api } from "../lib/clients";
import { useI18n } from "../lib/i18n";
import { useAsync } from "../lib/useAsync";

const TERMS = ["upfront", "net_15", "net_30", "net_60", "split_50_50", "milestones"] as const;
const emptyPairs = () => [0, 1, 2].map(() => ({ a: "", b: "" }));

export function Projects({ onNeedMfa }: { onNeedMfa: () => void }) {
  const { tr } = useI18n();
  const projects = useAsync(() => api.projects());
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const list: ProjectSummary[] = projects.data ?? [];

  async function act(run: () => Promise<unknown>) {
    try {
      await run();
      setError(null);
      await projects.reload();
    } catch (exc) {
      if (exc instanceof ApiError && exc.needsMfa) return onNeedMfa();
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }

  if (creating) return <ProjectForm onDone={() => { setCreating(false); void projects.reload(); }} />;
  return (
    <Card title={tr("projects")}>
      <div className="stack">
        <div className="row"><Button big onClick={() => setCreating(true)}>＋ {tr("newProject")}</Button></div>
        {error && <p className="error" role="alert">{error}</p>}
        <Feedback loading={projects.loading} error={projects.error} empty={!list.length}
          emptyText={tr("noItems")} loadingText={tr("loading")} />
        {list.map((project) => (
          <div key={project.id} className="row card">
            <strong style={{ flex: 1 }}>{project.name}</strong>
            <span className={`badge ${project.status === "active" ? "mint" : "sky"}`}>{project.status}</span>
            {project.status !== "active" ? (
              <Button variant="success" onClick={() => void act(() => api.activateProject(project.id))}>{tr("activate")}</Button>
            ) : (
              <Button variant="ghost" onClick={() => void act(() => api.pauseProject(project.id))}>{tr("pause")}</Button>
            )}
          </div>
        ))}
      </div>
    </Card>
  );
}

function ProjectForm({ onDone }: { onDone: () => void }) {
  const { tr, language } = useI18n();
  const ar = language === "ar";
  const [f, setF] = useState({
    name: "", summary: "", uvp: "", segments: "", proof: "", forbidden: "",
    currency: "SAR", listPrice: "", floor: "", discount: "10", threshold: "",
  });
  const [faqs, setFaqs] = useState(emptyPairs);
  const [objections, setObjections] = useState(emptyPairs);
  const [terms, setTerms] = useState<string[]>(["upfront"]);
  const [languages, setLanguages] = useState<string[]>(["ar", "en"]);
  const [error, setError] = useState<string | null>(null);
  const set = (key: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [key]: e.target.value });
  const lines = (text: string) => text.split("\n").map((s) => s.trim()).filter(Boolean);

  async function submit() {
    const brief = {
      name: f.name, summary: f.summary, unique_value_proposition: f.uvp, target_segments: lines(f.segments),
      faqs: faqs.filter((p) => p.a && p.b).map((p) => ({ question: p.a, answer: p.b })),
      expected_objections: objections.filter((p) => p.a && p.b).map((p) => ({ objection: p.a, approved_response: p.b })),
      proof_points: lines(f.proof), forbidden_claims: lines(f.forbidden), languages,
    };
    const policy = {
      currency: f.currency, list_price: f.listPrice, price_floor: f.floor, max_auto_discount_pct: f.discount,
      allowed_payment_terms: terms, approval_deal_value_above: f.threshold || null,
    };
    try {
      await api.createProject(brief, policy);
      onDone();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }

  const pairEditor = (items: { a: string; b: string }[], update: (next: { a: string; b: string }[]) => void,
                      labels: [string, string]) => items.map((item, i) => (
    <div key={i} className="grid" style={{ gridTemplateColumns: "1fr 1fr" }}>
      <input aria-label={labels[0]} placeholder={labels[0]} value={item.a}
        onChange={(e) => update(items.map((x, j) => (j === i ? { ...x, a: e.target.value } : x)))} />
      <input aria-label={labels[1]} placeholder={labels[1]} value={item.b}
        onChange={(e) => update(items.map((x, j) => (j === i ? { ...x, b: e.target.value } : x)))} />
    </div>
  ));

  return (
    <Card title={tr("newProject")}>
      <div className="stack">
        <label className="field">{ar ? "اسم المشروع" : "Project name"}<input value={f.name} onChange={set("name")} /></label>
        <label className="field">{ar ? "الوصف" : "Summary"}<textarea value={f.summary} onChange={set("summary")} /></label>
        <label className="field">{ar ? "الميزة التنافسية" : "Unique value proposition"}<textarea value={f.uvp} onChange={set("uvp")} /></label>
        <label className="field">{ar ? "الفئات المستهدفة (سطر لكل فئة)" : "Target segments (one per line)"}<textarea value={f.segments} onChange={set("segments")} /></label>
        <strong>{ar ? "الأسئلة الشائعة (3 على الأقل)" : "FAQs (at least 3)"}</strong>
        {pairEditor(faqs, setFaqs, ar ? ["السؤال", "الجواب"] : ["Question", "Answer"])}
        <Button variant="ghost" onClick={() => setFaqs([...faqs, { a: "", b: "" }])}>＋</Button>
        <strong>{ar ? "الاعتراضات المتوقعة والرد المعتمد (3 على الأقل)" : "Expected objections and approved responses (at least 3)"}</strong>
        {pairEditor(objections, setObjections, ar ? ["الاعتراض", "الرد المعتمد"] : ["Objection", "Approved response"])}
        <Button variant="ghost" onClick={() => setObjections([...objections, { a: "", b: "" }])}>＋</Button>
        <label className="field">{ar ? "إثباتات (سطر لكل إثبات)" : "Proof points (one per line)"}<textarea value={f.proof} onChange={set("proof")} /></label>
        <label className="field">{ar ? "ادعاءات ممنوعة (سطر لكل ادعاء)" : "Forbidden claims (one per line)"}<textarea value={f.forbidden} onChange={set("forbidden")} /></label>
        <div className="row">
          {(["ar", "en"] as const).map((code) => (
            <label key={code} className="row"><input type="checkbox" checked={languages.includes(code)}
              onChange={(e) => setLanguages(e.target.checked ? [...languages, code] : languages.filter((l) => l !== code))} />
              {code === "ar" ? "العربية" : "English"}</label>
          ))}
        </div>
        <strong>{ar ? "حدود صلاحيات الوكيل" : "Agent authority"}</strong>
        <div className="grid kpis">
          <label className="field">{ar ? "العملة" : "Currency"}<input maxLength={3} value={f.currency} onChange={set("currency")} /></label>
          <label className="field">{ar ? "السعر المعلن" : "List price"}<input inputMode="decimal" value={f.listPrice} onChange={set("listPrice")} /></label>
          <label className="field">{ar ? "السعر الأدنى" : "Price floor"}<input inputMode="decimal" value={f.floor} onChange={set("floor")} /></label>
          <label className="field">{ar ? "أقصى خصم تلقائي %" : "Max automatic discount %"}<input inputMode="decimal" value={f.discount} onChange={set("discount")} /></label>
          <label className="field">{ar ? "موافقتك فوق قيمة" : "Your approval above"}<input inputMode="decimal" value={f.threshold} onChange={set("threshold")} /></label>
        </div>
        <div className="row">
          {TERMS.map((term) => (
            <label key={term} className="row"><input type="checkbox" checked={terms.includes(term)}
              onChange={(e) => setTerms(e.target.checked ? [...terms, term] : terms.filter((x) => x !== term))} />{term}</label>
          ))}
        </div>
        {error && <p className="error" role="alert">{error}</p>}
        <div className="row">
          <Button big variant="success" onClick={() => void submit()}>{tr("done")}</Button>
          <Button big variant="ghost" onClick={onDone}>✕</Button>
        </div>
      </div>
    </Card>
  );
}
