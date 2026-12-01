import type { DealStage, Language } from "./types";

export const dir = (language: Language): "rtl" | "ltr" => (language === "ar" ? "rtl" : "ltr");

const ar = {
  appName: "DealPilot",
  dashboard: "لوحة التحكم",
  deals: "الصفقات",
  approvals: "الموافقات",
  projects: "المشاريع",
  settings: "الإعدادات",
  liveFeed: "سجل الأحداث المباشر",
  systemHealth: "حالة النظام",
  healthy: "يعمل بشكل سليم",
  incidentsOpen: "تنبيهات مفتوحة",
  activeDeals: "صفقات جارية",
  pendingApprovals: "بانتظار قرارك",
  wonDeals: "صفقات مكتملة",
  pipelineValue: "قيمة الصفقات",
  approve: "موافقة",
  reject: "رفض",
  note: "ملاحظة (اختياري)",
  takeOver: "استلام المحادثة",
  release: "إعادة للوكيل",
  send: "إرسال",
  messagePlaceholder: "اكتب رسالتك للعميل…",
  killSwitchOn: "إيقاف كل الإرسال فوراً",
  killSwitchOff: "استئناف الإرسال",
  killSwitchActive: "الإرسال متوقف",
  sandbox: "وضع التجربة",
  live: "تشغيل فعلي",
  signIn: "تسجيل الدخول",
  email: "البريد الإلكتروني",
  password: "كلمة المرور",
  mfaTitle: "التحقق بخطوتين",
  mfaCode: "رمز التطبيق (6 أرقام)",
  mfaEnroll: "امسح الرمز بتطبيق المصادقة ثم أدخل الرمز",
  verify: "تحقق",
  signOut: "تسجيل الخروج",
  language: "اللغة",
  noItems: "لا يوجد شيء الآن",
  loading: "جارٍ التحميل…",
  error: "حدث خطأ",
  needsMfa: "هذا الإجراء يحتاج التحقق بخطوتين",
  newProject: "مشروع جديد",
  activate: "تفعيل",
  pause: "إيقاف مؤقت",
  why: "السبب",
  conversation: "المحادثة",
  history: "سجل المراحل",
  markWon: "تأكيد الفوز بالصفقة",
  done: "تم",
} as const;

export type MessageKey = keyof typeof ar;

const en: Record<MessageKey, string> = {
  appName: "DealPilot",
  dashboard: "Dashboard",
  deals: "Deals",
  approvals: "Approvals",
  projects: "Projects",
  settings: "Settings",
  liveFeed: "Live activity",
  systemHealth: "System health",
  healthy: "All systems healthy",
  incidentsOpen: "Open alerts",
  activeDeals: "Active deals",
  pendingApprovals: "Waiting for you",
  wonDeals: "Deals won",
  pipelineValue: "Deal value",
  approve: "Approve",
  reject: "Reject",
  note: "Note (optional)",
  takeOver: "Take over",
  release: "Hand back to agent",
  send: "Send",
  messagePlaceholder: "Write your message to the customer…",
  killSwitchOn: "Stop all sending now",
  killSwitchOff: "Resume sending",
  killSwitchActive: "Sending is stopped",
  sandbox: "Sandbox",
  live: "Live",
  signIn: "Sign in",
  email: "Email",
  password: "Password",
  mfaTitle: "Two-factor verification",
  mfaCode: "Authenticator code (6 digits)",
  mfaEnroll: "Scan the code with your authenticator app, then enter the code",
  verify: "Verify",
  signOut: "Sign out",
  language: "Language",
  noItems: "Nothing here right now",
  loading: "Loading…",
  error: "Something went wrong",
  needsMfa: "This action needs two-factor verification",
  newProject: "New project",
  activate: "Activate",
  pause: "Pause",
  why: "Why",
  conversation: "Conversation",
  history: "Stage history",
  markWon: "Confirm deal won",
  done: "Done",
};

const dictionaries: Record<Language, Record<MessageKey, string>> = { ar, en };

export function t(language: Language, key: MessageKey): string {
  return dictionaries[language][key];
}

const stagesAr: Record<DealStage, string> = {
  new: "جديدة", researched: "قيد البحث", disqualified: "غير مناسبة", qualified: "مؤهلة",
  pending_first_approval: "بانتظار موافقة أول رسالة", contacted: "تم التواصل", follow_up: "متابعة",
  dormant: "خاملة", engaged: "تفاعل العميل", negotiating: "تفاوض", awaiting_approval: "بانتظار موافقتك",
  human_takeover: "تديرها أنت", contract_sent: "تم إرسال العقد", won: "مكتملة", lost: "خاسرة",
  opted_out: "طلب الإيقاف",
};

export function stageLabel(language: Language, stage: DealStage): string {
  return language === "ar" ? stagesAr[stage] : stage.replace(/_/g, " ");
}

const reasonsAr: Record<string, string> = {
  first_message_requires_approval: "أول رسالة لهذا العميل",
  binding_offer_requires_approval: "عرض ملزم",
  discount_above_cap: "خصم أكبر من الحد المسموح",
  below_price_floor_confirmation: "سعر أقل من الحد الأدنى",
  payment_term_not_allowed: "شرط دفع غير معتاد",
  deal_value_above_threshold: "قيمة صفقة كبيرة",
  contract_requires_approval: "إرسال عقد",
  invoice_requires_approval: "إرسال فاتورة",
  stage_change_requires_approval: "تغيير مرحلة حساس",
};

export function reasonLabel(language: Language, code: string): string {
  return language === "ar" ? reasonsAr[code] ?? code : code.replace(/_/g, " ");
}

const actionsAr: Record<string, string> = {
  send_message: "إرسال رسالة",
  offer_price: "عرض سعر",
  send_contract: "إرسال عقد",
  send_invoice: "إرسال فاتورة",
  schedule_call: "جدولة مكالمة",
  escalate_to_human: "سؤال للمالك",
  change_stage: "تغيير مرحلة الصفقة",
};

export function actionLabel(language: Language, kind: string): string {
  return language === "ar" ? actionsAr[kind] ?? kind : kind.replace(/_/g, " ");
}
