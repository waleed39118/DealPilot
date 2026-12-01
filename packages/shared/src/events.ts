import type { ActivityEvent, Language } from "./types";

type Params = ActivityEvent["params"];
const p = (params: Params, key: string): string => String(params[key] ?? "");

const templatesAr: Record<string, (params: Params) => string> = {
  "project.icp_ready": (x) => `تم تحليل المشروع «${p(x, "project")}» وتحديد العميل المثالي`,
  "project.icp_low_confidence": (x) => `تحليل «${p(x, "project")}» بثقة منخفضة — يُنصح بإثراء بطاقة المشروع`,
  "prospects.found": (x) => `تم العثور على ${p(x, "found")} عملاء محتملين جدد`,
  "prospects.none_found": () => "لم يُعثر على عملاء جدد مطابقين",
  "approval.requested": (x) => `مطلوب قرارك: ${p(x, "company")}`,
  "approval.approved": () => "تمت الموافقة",
  "approval.rejected": () => "تم الرفض",
  "message.sent": (x) => `تم إرسال رسالة إلى ${p(x, "company")}`,
  "message.received": () => "رد جديد من عميل",
  "offer.sent": (x) => `تم إرسال عرض بقيمة ${p(x, "amount")} ${p(x, "currency")} إلى ${p(x, "company")}`,
  "contract.sent": () => "تم إرسال العقد",
  "deal.won": (x) => `تم إغلاق الصفقة بنجاح مع ${p(x, "company")}`,
  "deal.lost": (x) => `أُغلقت الصفقة مع ${p(x, "company")}`,
  "deal.takeover": () => "استلمت المحادثة؛ الوكيل متوقف لهذه الصفقة",
  "deal.released": () => "أُعيدت المحادثة للوكيل",
  "deal.question": (x) => `الوكيل يحتاج معلومة منك بخصوص ${p(x, "company")}`,
  "action.deferred": () => "تأجيل الإرسال إلى وقت مناسب للعميل",
  "action.denied": (x) => `تم منع إجراء بسبب: ${p(x, "reasons")}`,
};

export function describeEvent(event: ActivityEvent, language: Language): string {
  if (language === "ar") {
    const template = templatesAr[event.code];
    if (template) return template(event.params);
    if (event.code.startsWith("incident.")) {
      return event.type === "incident_resolved" ? "تم حل مشكلة تقنية تلقائياً" : `تنبيه تقني: ${p(event.params, "action")}`;
    }
    if (event.code.startsWith("action.failed")) return "تعذر تنفيذ إجراء؛ يجري التعامل معه";
  }
  return event.summary;
}

export const severityColor = (severity: ActivityEvent["severity"]): "mint" | "sky" | "amber" | "red" =>
  severity === "success" ? "mint" : severity === "warning" ? "amber" : severity === "critical" ? "red" : "sky";
