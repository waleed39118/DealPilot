# دليل التثبيت والتشغيل والربط

يغطي هذا الدليل: قاعدة البيانات، والخادم، ومزودي النموذج اللغوي، والبريد، وواتساب والمكالمات، ومصادر البيانات، والفواتير، وتطبيقي سطح المكتب والهاتف، ثم الانتقال من وضع التجربة إلى التشغيل الفعلي.

> **قاعدة ذهبية:** لا تضع أي مفتاح في الكود أو في المحادثات أو في المستودع. كل المفاتيح تُوضع في متغيرات البيئة لدى مزود الاستضافة فقط.

---

## 1. المتطلبات

| الأداة | الإصدار |
|--------|---------|
| Python | 3.12 أو أحدث |
| Node.js | 22 |
| حساب Supabase | مشروعان منفصلان: تجربة (sandbox) وتشغيل فعلي (live) |
| استضافة حاويات | Render أو أي مزود يدعم Docker |
| Rust | لبناء تطبيق سطح المكتب فقط |

---

## 2. قاعدة البيانات (Supabase)

1. أنشئ مشروعاً في Supabase لكل بيئة.
2. طبّق الترحيلات بالترتيب. الطريقة الأولى عبر سطر الأوامر:

```bash
supabase link --project-ref <PROJECT_REF>
```

```bash
supabase db push
```

   أو انسخ محتوى الملفات `supabase/migrations/0001…`، ثم `0002…`، ثم `0003…` بالترتيب إلى محرر SQL.

3. **فعّل المصادقة الثنائية:** Authentication → Multi-Factor → تفعيل **TOTP**.
4. اجمع القيم التالية:
   - `SUPABASE_URL` ومفتاح `anon` (للتطبيقين) ومفتاح `service_role` (للخادم فقط).
   - **رابط الاتصال بقاعدة البيانات `DATABASE_URL`:** استخدم الاتصال المباشر أو **Session pooler (المنفذ 5432)**. لا تستخدم Transaction pooler، لأن الخادم يستخدم asyncpg مع جمل مُعدّة مسبقاً.
5. أنشئ أول مستخدم من Authentication → Users، ثم اربطه بحساب (Tenant) من محرر SQL:

```sql
insert into public.tenants (name) values ('اسم شركتك') returning id;
-- ضع المعرّفين مكان <TENANT_ID> و<USER_ID>
insert into public.memberships (tenant_id, user_id, role) values ('<TENANT_ID>', '<USER_ID>', 'owner');
```

   الأدوار: `owner` (كل الصلاحيات)، `approver` (الموافقات والاستلام والرسائل)، `viewer` (اطلاع فقط).

---

## 3. توليد المفاتيح السرية

شغّل الأمر التالي مرة لكل مفتاح، وضع الناتج في متغيرات البيئة:

```bash
python -c "import base64,secrets;print(base64.b64encode(secrets.token_bytes(32)).decode())"
```

| المتغير | الاستخدام |
|---------|-----------|
| `MASTER_ENCRYPTION_KEY` | المفتاح الرئيسي لتشفير البيانات (إلزامي) |
| `BLIND_INDEX_KEY` | فهرس البحث غير الكاشف. مستحسن، وضروري قبل أي تغيير للمفتاح الرئيسي |
| `INBOUND_EMAIL_TOKEN` | جزء سري في رابط البريد الوارد (أي نص عشوائي طويل) |

**احتفظ بنسخة آمنة من المفتاح الرئيسي.** فقدانه يعني فقدان القدرة على فك تشفير البيانات.

---

## 4. الخادم (Render أو أي مزود Docker)

صورة واحدة من `backend/Dockerfile` تُشغَّل كخدمتين:

| الخدمة | الأمر | فحص الصحة |
|--------|-------|-----------|
| Web (API) | الأمر الافتراضي في الصورة | `/health/ready` |
| Background Worker | `python -m app.workers.main` | — |

ضع متغيرات البيئة في الخدمتين، وقائمتها الكاملة في `backend/.env.example`. الحد الأدنى للتجربة:

```
APP_MODE=sandbox
DATABASE_URL=...
SUPABASE_URL=...
SUPABASE_SERVICE_ROLE_KEY=...
MASTER_ENCRYPTION_KEY=...
PUBLIC_BASE_URL=https://<عنوان خدمة الويب>
CORS_ALLOWED_ORIGINS=tauri://localhost,http://localhost:1420
SANDBOX_ALLOWED_EMAILS=بريدك@example.com
SANDBOX_ALLOWED_PHONES=+9665XXXXXXXX
```

---

## 5. مزودا النموذج اللغوي

يدعم النظام أي مزود يقدّم واجهة **chat completions** القياسية. اختر شركتين مختلفتين للأساسي والاحتياطي:

```
LLM_PRIMARY_PROVIDER=اسم-للعرض
LLM_PRIMARY_BASE_URL=https://.../v1
LLM_PRIMARY_API_KEY=...
LLM_PRIMARY_MODEL=...
LLM_PRIMARY_FAST_MODEL=...
LLM_FALLBACK_PROVIDER=...
LLM_FALLBACK_BASE_URL=...
LLM_FALLBACK_API_KEY=...
LLM_FALLBACK_MODEL=...
```

`LLM_PRIMARY_BASE_URL` هو العنوان الذي يسبق `/chat/completions` مباشرة.

---

## 6. البريد الإلكتروني

### SendGrid (الأساسي)
1. وثّق نطاقك (Domain Authentication) وفعّل **SPF وDKIM وDMARC**. بدونها تذهب الرسائل إلى البريد المزعج.
2. ضع القيم: `SENDGRID_API_KEY` و`EMAIL_FROM_ADDRESS` و`EMAIL_FROM_NAME`.
3. **Event Webhook:**
   - العنوان: `https://<API>/webhooks/email/sendgrid`
   - فعّل **Signed Event Webhook**، وضع المفتاح العام في `SENDGRID_WEBHOOK_PUBLIC_KEY`.
4. **Inbound Parse (لاستقبال ردود العملاء):** `https://<API>/webhooks/email/inbound/<INBOUND_EMAIL_TOKEN>`

### Resend (الاحتياطي)
1. ضع `RESEND_API_KEY`.
2. اضبط الـ Webhook على `https://<API>/webhooks/email/resend`، وضع السر في `RESEND_WEBHOOK_SECRET`.

---

## 7. واتساب والمكالمات (Twilio)

1. ضع `TWILIO_ACCOUNT_SID` و`TWILIO_AUTH_TOKEN`.
2. **واتساب:**
   - سجّل رقم المرسل في WhatsApp Business، وضعه في `TWILIO_WHATSAPP_SENDER`.
   - أنشئ قالبَي «أول تواصل» (عربي وإنجليزي) واحصل على موافقة Meta عليهما.
   - **يجب أن يتضمن كل قالب:** التعريف بأن المرسل مساعد آلي يتواصل نيابة عن شركتك، وطريقة الإيقاف («أرسل إيقاف أو STOP»).
   - المتغيّران `{{1}}` = الاسم الأول للعميل، و`{{2}}` = اسم الشركة.
   - ضع معرّفي القالبين في `TWILIO_WHATSAPP_TEMPLATE_AR` و`TWILIO_WHATSAPP_TEMPLATE_EN`.
   - في إعدادات الرقم، اضبط عنوان «A message comes in» على `https://<API>/webhooks/twilio/inbound`.
3. **المكالمات:** ضع رقم المتصل في `TWILIO_VOICE_NUMBER`. يضبط النظام عنوان المكالمة تلقائياً لكل اتصال.
4. **الفاكس:** خدمة Twilio للفاكس متوقفة. اختر مزود فاكس، ثم ضع `FAX_API_URL` و`FAX_API_KEY`. يرسل المحوّل `{to, subject, text, reference}`، فاربطه بواجهة مزودك أو ضع بوابة صغيرة بينهما.

---

## 8. مصادر البيانات والفواتير

| المتغير | الخدمة |
|---------|--------|
| `APOLLO_API_KEY` | البحث عن جهات الاتصال. بدون هذا المفتاح يُستخدم مصدر تجريبي آمن |
| `HUNTER_API_KEY` | التحقق من صلاحية البريد |
| `STRIPE_SECRET_KEY` | إصدار الفواتير وإرسالها |

---

## 9. تطبيق سطح المكتب

```bash
cp apps/desktop/.env.example apps/desktop/.env
```

املأ في الملف `VITE_SUPABASE_URL` و`VITE_SUPABASE_ANON_KEY` و`VITE_API_URL`. ثم من جذر المستودع:

```bash
npm ci
```

```bash
npm run tauri dev -w @dealpilot/desktop
```

**الإصدار والتحديثات الموقعة:**

1. أنشئ مفتاح توقيع التحديثات:
   ```bash
   npx tauri signer generate -w ~/.tauri/dealpilot.key
   ```
   ضع المفتاح العام في `apps/desktop/src-tauri/tauri.conf.json` ← `plugins.updater.pubkey`، وضع عنوان خادم التحديثات في `endpoints`.
2. ولّد الأيقونات:
   ```bash
   npm run tauri icon path/to/logo.png -w @dealpilot/desktop
   ```
3. ابنِ التطبيق، مع ضبط `TAURI_SIGNING_PRIVATE_KEY` في بيئة البناء:
   ```bash
   npm run tauri build -w @dealpilot/desktop
   ```

---

## 10. تطبيق الهاتف (Expo)

1. ضع `supabaseUrl` و`supabaseAnonKey` و`apiUrl` في `apps/mobile/app.json` ← `expo.extra`.
2. أنشئ مشروع EAS، وضع `eas.projectId`. هذا المعرّف ضروري لإشعارات الهاتف.
3. التشغيل للتطوير:
   ```bash
   cd apps/mobile && npm ci && npx expo start
   ```
4. البناء للمتاجر:
   ```bash
   npx eas build
   ```
   والتحديثات الفورية (JavaScript فقط) عبر `npx eas update` مع تفعيل Code Signing.
5. (اختياري) ضع `EXPO_ACCESS_TOKEN` في الخادم لتأمين إرسال الإشعارات.

---

## 11. التجربة الآمنة قبل التشغيل الفعلي

اترك `APP_MODE=sandbox`. في هذا الوضع يُمنع كل مستلم غير موجود في قوائم `SANDBOX_ALLOWED_*`.

1. أنشئ مشروعاً كاملاً بحقوله الإلزامية، ثم فعّله بعد التحقق بخطوتين.
2. راقب سجل الأحداث المباشر: تحليل المشروع ← العثور على عملاء ← طلب موافقة على أول رسالة.
3. اختبر الإرسال إلى بريدك ورقمك المسموحين فقط.
4. **اختبر التعافي عمداً:**
   - ضع مفتاحاً خاطئاً لـ SendGrid. يجب أن ينتقل البريد إلى Resend، وتظهر حادثة، ويصلك إشعار.
   - افصل الإنترنت عن الخادم لدقائق. يجب أن تفتح حادثة ثم تُغلق تلقائياً عند العودة.
5. اختبر زر الإيقاف العام، وصفحة إلغاء الاشتراك، وطلب «إيقاف» عبر واتساب.

### قائمة التحقق للانتقال إلى `APP_MODE=live`
- [ ] مراجعة قانونية للأسواق المستهدفة (`EMAIL_CONSENT_COUNTRIES`، والمكالمات، وواتساب).
- [ ] قوالب واتساب معتمدة وتتضمن التعريف والإيقاف.
- [ ] نطاق البريد موثّق (SPF وDKIM وDMARC).
- [ ] المصادقة الثنائية مفعّلة لكل مستخدم بدور `owner` أو `approver`.
- [ ] `COMPANY_LEGAL_NAME` و`COMPANY_POSTAL_ADDRESS` و`PRIVACY_POLICY_URL` مضبوطة.
- [ ] مزود احتياطي للنموذج اللغوي من شركة مختلفة.
- [ ] نسخة آمنة من المفتاح الرئيسي ومن `BLIND_INDEX_KEY`.

النظام **يرفض البدء** في الوضع الفعلي إذا نقص أي إعداد إلزامي، ويعرض قائمة بكل ما ينقص.

---

## 12. تشغيل الاختبارات محلياً

```bash
cd backend && pip install -e ".[dev]"
```

```bash
ruff check . && ruff format --check . && mypy && pytest
```

اختبارات قاعدة البيانات تحتاج PostgreSQL مؤقتاً. لا تستخدم قاعدة الإنتاج أبداً:

```bash
TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgres pytest
```

```bash
PGHOST=localhost PGUSER=postgres PGPASSWORD=postgres supabase/tests/run_local.sh
```
