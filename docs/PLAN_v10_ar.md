# خطة تطوير vdesk OS — من سطح مكتب في المتصفح إلى توزيعة لينكس حقيقية

> **المرجع:** طلبك: حل مشكلة `--no-sandbox`، نسخة لينكس طبيعية كاملة تتعامل كأنها لينكس حقيقي، وخطة تطوير شاملة (اتصال، واجهة، systemd، توزيعة، وكل شيء).
> **الحالة الحالية:** v10.3.0-light — Debian 13 + XFCE + مستخدم `vdesk` حقيقي + VDS3 + حافظة/ملفات + تخزين دائم + واجهة عربية RTL + معالج إعداد + قائمة تطبيقات + `vdesk` CLI + نسخ احتياطي.
> **الاتجاه:** v10 (اتصال VDS3) → v11 (نظام systemd مزدوج) → v12 (توزيعة كاملة).
> **تم في v10.0.0-light:** البند 2 من أولويات الثلاثين يوماً (i18n/RTL + معالج الإعداد الأول + قائمة التطبيقات + `vdesk` CLI + نسخ احتياطي محلي).
> **تم في v10.1.0-light:** VDS3 – المرحلة C1 (إطار 16 بايت + قنوات + ACK/NACK + كاش الـ keyframe + استئناف الجلسة بدون IDR).
> **تم في v10.2.0-light:** VDS3 – المرحلة C2 (تحكم ازدحام شبيه GCC + FPS متكيف + استرجاع NACK؛ FEC وROI مؤجلان لـ C3 مع WebTransport).
> **تم في v10.3.0-light:** S1 – ترقية الـ shim (مؤقتات systemd + فلاتر journalctl + وحدات المستخدم + مؤقت نسخ احتياطي يومي). المتبقي: VDS3 C3 (WebTransport/QUIC + FEC + ROI)، restic لمكان خارجي، U2/U3 (مبدّل نوافذ، PWA/Tauri).

---

## 0. الرؤية

**vdesk OS** = توزيعة لينكس كاملة تعمل من المتصفح (أو عميل نيتف) بنفس إحساس الجهاز الحقيقي:

- مستخدم حقيقي (uid 1000) بصلاحيات `sudo`، بيت منفصل `/home/vdesk`، وجلسة D-Bus قياسية.
- تطبيقات تعمل من القائمة من غير أي أعلام يدوية (`--no-sandbox` انتهت).
- نظام ملفات دائم على `/persist` كأنه قرص حقيقي، مع `apt` و`flatpak`.
- نظام خدمات (systemd أو بديل متوافق) يدير كل شيء: الجلسة، العرض، الشبكة، النسخ الاحتياطي.
- اتصال منخفض الكمون (هدف < 100ms زمن عرض، < 50ms إدخال) يعمل على 4G وWi-Fi ضعيف.
- واجهة عربية RTL احترافية + إنجليزي، PWA + عميل Tauri.

---

## 1. خط الأساس: ما الموجود الآن (v9.0.0-light)

| المحور | الحالة في v9 | الفجوة نحو "لينكس حقيقي" |
|---|---|---|
| القاعدة | Debian 13 (trixie) slim + XFCE 4.20 + ثيم Miserable | هوية توزيعة، مثبّت، مستودع حزم |
| المستخدم | `vdesk` uid 1000، `sudo` NOPASSWD، `/home/vdesk` دائم | مستخدمون متعددون، تغيير كلمة السر، 2FA |
| الجلسة | Xvfb + XFCE + D-Bus على `/run/user/1000/bus` | systemd --user، logind، portals، صوت |
| الساندبوكس | فحص قدرات عند الدخول + `chrome-sandbox` 4755 + `/etc/chromium.d` + `ELECTRON_DISABLE_SANDBOX` تلقائياً | ساندبوكس نواة حقيقي عند توفر الصلاحيات |
| العرض | H.264 Baseline 60fps + WebCodecs + patch سريع (palette/LZ4) | AV1/ROI، FEC، ترميز متكيف بالكامل |
| النقل | WebSocket + VDS2 (flow control، stats 1Hz، clipboard history) | WebTransport/QUIC، قنوات، استئناف جلسة |
| الحافظة | Ctrl+C/V مباشر + سجل 8 عناصر | تاريخ أطول، بحث، تثبيت، صور/HTML |
| الملفات | رفع مُجزّأ 1MB × 3 + X-Accel + مجلدات + فرز/حذف جماعي | معاينة، مزامنة، مشاركة روابط |
| التخزين | `/persist` كقرص كامل + etc-persist + استعادة الجلسة | نسخ احتياطي restic، تحديثات ذرية، تراجع |
| الخدمات | shim لـ systemctl/journalctl/loginctl + watchdog | systemd حقيقي (وضع مزدوج) |
| الأمان | كوكي جلسة + Tailscale + عزل موارد | 2FA، Xauth، fail2ban، توقيع الصور |
| الواجهة | تصميم Midnight Glass + dock + لوحة أوامر + داشبورد | RTL/عربي كامل، ثيمات، قائمة تطبيقات، إشعارات |

### قيد المنصة الذي يجب التعامل معه بصراحة

الحاوية على CranL تعمل بـ Docker افتراضي: **بدون `CAP_SYS_ADMIN`**، و**seccomp يحجب `clone(CLONE_NEWUSER)`**، و`NoNewPrivs=0`. النتيجة:

- ساندبوكس Chromium (namespace) مستحيل (userns محجوب).
- ساندبوكس SUID مستحيل أيضاً (يحتاج `CAP_SYS_ADMIN` لإنشاء PID/net namespace).
- systemd الحقيقي كـ PID 1 يحتاج صلاحيات cgroup غير متاحة.

**الحل المعتمد في v9:** الجلسة تعمل كمستخدم غير root (فلا يوجد رفض "running as root")، وفحص عند الدخول يكتب `sandbox-mode`، والملفات التعريفية تضيف `--no-sandbox` **بشكل شفاف** فقط عندما تكون النواة عاجزة — المستخدم لا يكتبه أبداً. على منصة تسمح بالصلاحيات، الساندبوكس يعمل تلقائياً بدون أي تغيير.

---

## 2. محور الاتصال — VDS3 فوق WebTransport + WebSocket

### 2.1 المشاكل الحالية

1. **TCP Head-of-Line:** الفيديو والإدخال على نفس الاتصال؛ فقدان حزمة فيديو يؤخر الإدخال.
2. **لا FEC ولا إعادة إرسال ذكية:** فقدان 1% على 4G يسبب تجمّد لحظي.
3. **تحكم ازدحام بسيط:** RTT + طابور الديكود فقط، بدون قياس فقدان أو تدرّج RTT.
4. **إعادة الاتصال = IDR جديد:** لا استئناف لحالة المشفّر.
5. **جودة ثابتة الإطار:** 60fps دائماً حتى على روابط ضعيفة.
6. **لا قناة إدخال منفصلة:** كل شيء على نفس WebSocket.

### 2.2 الأهداف القابلة للقياس

| المقياس | الهدف |
|---|---|
| زمن العرض (glass-to-glass) | < 90ms على LAN، < 130ms على 4G |
| زمن استجابة الإدخال p95 | < 50ms |
| معدل الإطارات | 60fps @ 3Mbps، 30fps @ 800kbps، 15fps @ 400kbps |
| زمن الاستئناف بعد انقطاع | < 250ms بدون reload |
| نسبة فقدان محتملة | 2% بدون تجمّد (FEC + NACK) |

### 2.3 معمارية VDS3

```mermaid
flowchart LR
  subgraph Browser[عميل vdesk]
    UI[الواجهة] --> DEC[فك H.264 WebCodecs]
    UI --> IN[قناة الإدخال]
    UI --> CL[الحافظة]
    UI --> FS[الملفات]
    IN --> WT[WebTransport / WS fallback]
    DEC --> WT
    CL --> WT
    FS --> HTTP[HTTP/2 bridge]
  end
  WT --> AG[vdesk-agent VDS3]
  AG --> X[Xvfb + XFCE]
  AG --> ENC[x264 + patch + FEC]
  HTTP --> BR[desk_bridge + Nginx X-Accel]
  BR --> DISK[/persist]
```

**طبقة النقل:**

| الطبقة | التقنية | الاستخدام |
|---|---|---|
| أساسي | WebTransport (HTTP/3 QUIC) | فيديو (streams)، إدخال (datagrams)، حافظة، تحكم |
| احتياطي | WebSocket (TCP) | نفس البروتوكول إذا فشل QUIC أو الحافة لا تدعم H3 |
| ملفات | HTTP/2 + X-Accel | رفع مُجزّأ وتحميل من Nginx |
| إدخال | QUIC datagrams (غير موثوق) | زمن أدنى بدون انتظار إعادة الإرسال |

> ملاحظة منصة: إن لم تدعم حافة CranL HTTP/3، نفتح QUIC مباشرة عبر منفذ UDP على Tailscale (أو نفق QUIC خاص)، وإلا نبقى على WebSocket مع FEC + قنوات منطقية.

**إطار الرسالة VDS3 (16 بايت):**

| الحقل | الحجم | الوصف |
|---|---|---|
| version | 1 | 3 |
| type | 1 | VIDEO/PATCH/INPUT/CLIP/STATS/CONTROL/ACK/... |
| flags | 1 | KEY/RETRANSMIT/FEC/NACK |
| channel | 1 | 0 تحكم، 1 فيديو، 2 إدخال، 3 حافظة، 4 ملفات، 5 إحصائيات |
| seq | 4 | تسلسل لكل قناة |
| timestamp | 4 | زمن الإرسال (µs) لقياس RTT |
| length | 4 | طول الحمولة |

**الميزات الجديدة:**

1. **قنوات مستقلة + credit flow control** لكل قناة (نافذة بايتات/إطارات).
2. **ACK لكل إطار + NACK** للـ patches؛ الفيديو يعتمد على FEC + IDR عند الفقدان الكبير.
3. **FEC:** XOR/Reed-Solomon بنسبة 10–20% لكل GOP (قابل للضبط حسب فقدان مُقاس).
4. **Keyframe cache:** الـ agent يحتفظ بآخر IDR (وأيضاً آخر P-frame) — العميل الجديد أو العائد يستلمه فوراً بدون انتظار.
5. **Session resume token:** العميل يخزن token؛ بعد انقطاع < 10 ثوانٍ يستأنف نفس الجلسة (نفس المشفّر، نفس الحافظة، بدون IDR إن أمكن).
6. **Adaptive FPS + ROI:** الـ agent يغيّر fps (60/30/15) وCRF وmaxrate حسب تقرير العميل؛ خريطة QP للـ ROI (النص/الشريط العلوي) لتحسين حدة النص.
7. **GCC-like congestion control في العميل:** تدرّج RTT + طابور الديكود + فقدان → AIMD على البتريت مع hysteresis.
8. **Pacing:** توزيع الإطارات على المدة بدل دفعات.

### 2.4 مراحل الاتصال

| المرحلة | المدة | المخرجات |
|---|---|---|
| C1 | أسبوعان | VDS3 framing + قنوات + ACK/NACK + keyframe cache + resume token (فوق WebSocket) |
| C2 | 3 أسابيع | GCC controller + FEC + adaptive FPS + ROI + إدخال datagram |
| C3 | 3–4 أسابيع | WebTransport server (quinn/quiche sidecar) + fallback + اختبار حافة |
| C4 | أسبوعان | ضبط نهائي + قياسات + لوحة "طبيب الاتصال" |

### 2.5 التقنيات

- **الـ agent:** C (x264، lz4، X11) + sidecar بـ Rust (`quinn`) لـ QUIC إن لزم.
- **العميل:** WebCodecs، WebTransport API، OffscreenCanvas، WebGL للـ scaling.
- **الحافة:** Nginx (WS/HTTP2) + Caddy/Envoy إن سمحت المنصة بـ HTTP/3.

---

## 3. محور الواجهة — نظام تصميم v10

### 3.1 الأساس

| العنصر | القرار |
|---|---|
| الثيمات | Midnight (الحالي)، Dawn (فاتح)، Auto حسب النظام |
| الألوان | Tokens مركزية + 6 ألوان تمييز |
| الخطوط | system-ui + monospace للأرقام (JetBrains Mono إن توفر) |
| الحركة | انتقالات 150–300ms، احترام `prefers-reduced-motion` |
| اللغة | عربي RTL كامل + إنجليزي + فرنسي (i18n بملفات JSON) |
| الوصول | WCAG AA، تنقل كامل بالكيبورد، تسميات ARIA، تباين عالٍ |
| الكثافة | مريح / مضغوط |

### 3.2 الشاشات والمكونات

1. **الشريط العلوي:** الهوية، "pill" الجودة، الإحصائيات، لوحة الأوامر، الخروج.
2. **Dock:** الحافظة، الملفات، الإعدادات، ملء الشاشة، **قائمة التطبيقات** (جديد).
3. **لوحة الحافظة:** سجل أطول (24 عنصراً)، بحث، تثبيت، صور/HTML (لاحقاً).
4. **مدير الملفات:** قائمة/شبكة، معاينة صور/نصوص، سحب وإفلات، طابور رفع، تحديد متعدد.
5. **الإعدادات:** الجودة، الداشبورد (RTT/bitrate/ترميز/طابور)، العرض، الصوت (لاحقاً)، الكيبورد، المستخدمون، التحديثات، حول.
6. **لوحة الأوامر (Ctrl+K):** تنقل، تطبيقات، ملفات، حافظة، تشخيص.
7. **مبدّل النوافذ (Alt+Tab):** قائمة نوافذ السطح البعيد عبر API جديد (wmctrl) مع أيقونات.
8. **الإشعارات:** جسر libnotify/D-Bus → Web Notifications.
9. **سطح المكتب الافتراضي:** مؤشر مساحات العمل.
10. **الموبايل:** لمس (نقر، سحب، قرص تكبير، تمرير بإصبعين، ضغط طويل = زر أيمن)، كيبورد على الشاشة.
11. **PWA:** manifest، عمل بدون اتصال للهيكل، share target لرفع الملفات، اختصارات.
12. **عميل Tauri:** أيقونة صينية، اختصارات عامة، حافظة نيتف، نوافذ متعددة، تحديث تلقائي.

### 3.3 الأداء

- فك وترميز في Web Worker مع OffscreenCanvas.
- إيقاف image smoothing للـ patches، DPR متكيف.
- ميزانية ذاكرة ومراقبة تسريب.

### 3.4 مراحل الواجهة

| المرحلة | المدة | المخرجات |
|---|---|---|
| U1 | أسبوعان | i18n/RTL + ثيمات + قائمة التطبيقات + إشعارات |
| U2 | 3 أسابيع | مبدّل النوافذ + معاينات الملفات + إدارة الرفع + لمس/OSK |
| U3 | 4 أسابيع | PWA + عميل Tauri |

---

## 4. محور النظام — systemd (وضع مزدوج)

### 4.1 الوضع الحالي

- `systemctl`/`journalctl`/`loginctl`/`busctl` = shim بايثون + `systemd_shim.py` + `service-watchdog.py`.
- يعمل في حاويات بلا صلاحيات، ويغطي: start/stop/restart/enable/status/is-active.

### 4.2 الهدف: وضعان

**الوضع A — systemd حقيقي (على منصة تسمح):**
- الكشف عند الإقلاع: إذا كان PID 1 يملك `CAP_SYS_ADMIN` وcgroup v2 قابل للتفويض → `exec /lib/systemd/systemd`.
- الوحدات: `vdesk-agent.service`، `vdesk-session@1000.service` (يشغّل `systemd --user`)، `nginx`، `desk-bridge`، `desktop-auth`، `tailscale`، `vdesk-sandbox`، `etc-persist`، `backup`، `x11`، `dbus-broker`، `pipewire`، `xdg-desktop-portal`.
- `logind` (seat0)، `journald` دائم على `/persist/var/log/journal`.
- جلسة المستخدم: `systemd --user` يدير `xfce4-session.service`، `pipewire`، `portal`، تطبيقات المستخدم.

**الوضع B — shim متوافق (الحالي، للحاويات المحدودة):**
- دعم `Type=notify`/`watchdog`، `Timers`، `Socket activation`، `Drop-ins`، `systemctl edit`، `journalctl -u -f --since`، `systemd-run`، `loginctl` sessions.
- مدير مستخدم مصغّر `vdesk-userd` يدير وحدات `~/.config/systemd/user` بنفس CLI (`systemctl --user`).

### 4.3 كتالوج الخدمات (مشترك)

| الوحدة | النوع | الوصف | تبعيات |
|---|---|---|---|
| `vdesk-x11` | simple | Xvfb :1 | - |
| `vdesk-session@1000` | simple | جلسة XFCE كمستخدم vdesk | x11، dbus |
| `vdesk-agent` | simple | بث H.264 + إدخال + حافظة | x11 |
| `desk-bridge` | simple | ملفات + حافظة HTTP | - |
| `desktop-auth` | simple | تسجيل الدخول والكوكي | - |
| `gateway-nginx` | simple | البوابة والـ WebSocket | agent، bridge، auth |
| `vdesk-sandbox` | simple | إصلاح chrome-sandbox + التفافات | - |
| `etc-persist` | simple | مزامنة /etc | - |
| `tailscale` | simple | شبكة خاصة | - |
| `backup` | timer | restic → S3/R2 | - |
| `watchdog` | simple | مراقبة وإعادة تشغيل | - |

### 4.4 التسجيل والموارد والتحديث

- **Logging:** journal موحّد (JSON)، تدوير، `journalctl` مع فلاتر.
- **الموارد:** cgroups v2 لكل تطبيق (libcgroup_proc)، حدود CPU/ذاكرة، OOM score، أولوية للـ agent.
- **التحديثات:** ترحيلات مرقّمة (`migrate-vN.sh`)، تحديث `/usr` تراكمي غير مدمّر، لقطة قبل التحديث + تراجع.
- **الاستقرار:** حارس crash-loop، إعادة تشغيل متدرجة، فحص صحة قبل/بعد.

### 4.5 مراحل النظام

| المرحلة | المدة | المخرجات |
|---|---|---|
| S1 | أسبوعان | ترقية shim (timers، notify، journal filters، user units) |
| S2 | 4 أسابيع | وضع systemd الحقيقي + systemd --user + journald + logind (على VM/منصة مميزة) |
| S3 | أسبوعان | حدود موارد + watchdog v2 + إطار تحديث/تراجع |

---

## 5. محور التوزيعة — vdesk OS

### 5.1 الهوية والتجربة الأولى

- `/etc/os-release`: "vdesk OS 10 (Debian 13 base)"، شعار، خلفيات، تطبيق ترحيب.
- **معالج الإعداد الأول:** اللغة (عربي/إنجليزي)، الكيبورد، المنطقة الزمنية، كلمة السر، تسجيل Tailscale (اختياري)، تفعيل Flatpak.

### 5.2 الحزم والتطبيقات

- `apt` (مع `/usr` الدائم) + **Flatpak/Flathub** لتطبيقات سطح المكتب.
- أمر `vdesk install/uninstall/search` يغلّف apt/flatpak.
- **مستودع apt خاص** بحزم vdesk (agent، shell، theme، sandbox) موقّع.
- تطبيقات افتراضية: Chromium، Thunar، Mousepad، xfce4-terminal، Ristretto، آلة حاسبة، أرشيف.
- **متجر تطبيقات** داخل اللوحة (بحث/تثبيت Flatpak) — لاحقاً.

### 5.3 المستخدمون والصلاحيات

- `vdesk` (uid 1000) + `sudo`، إمكانية إضافة مستخدمين، تغيير كلمة السر من الواجهة.
- SSH server (اختياري، مغلق افتراضياً)، سياسة sudo، مفاتيح.
- **2FA (TOTP)** لتسجيل دخول الويب، قائمة جلسات وإبطالها.

### 5.4 التخزين والنسخ الاحتياطي

- تخطيط `/persist`، عرض استهلاك القرص، تنظيف، حصص.
- **restic** إلى S3/R2/B2: نسخ تزايدي مشفّر، جدولة، معالج استعادة.
- لقطة محلية قبل كل تحديث.

### 5.5 الشبكة

- Tailscale (Serve/Funnel)، نطاقات مخصصة، Port Gateway، DNS، جدار ناري، fail2ban.
- اتصال مباشر على LAN + ترحيل تلقائي.

### 5.6 التوزيع والتحديث

- صورة OCI (الحالي) + **توقيع الصور** (cosign) + SBOM + فحص CVE.
- **صور VM** (qcow2/OVA) + **مثبّت** (debootstrap + Calamares) — لاحقاً.
- قنوات stable/edge، فحص تحديث + تحديث بضغطة + تراجع.
- إطار ترحيلات (`migrate-vN.sh`) مع طوابع إصدار.

### 5.7 مراحل التوزيعة

| المرحلة | المدة | المخرجات |
|---|---|---|
| D1 | أسبوعان | هوية + معالج إعداد + Flatpak + قائمة تطبيقات |
| D2 | 3 أسابيع | restic + إدارة قرص + تحديثات/تراجع + توقيع |
| D3 | 4–6 أسابيع | صور VM + مثبّت + مستودع apt |

---

## 6. خارطة الطريق الزمنية (12 أسبوعاً)

| الأسبوع | الاتصال | الواجهة | النظام | التوزيعة |
|---|---|---|---|---|
| 1–2 | C1 بدء | U1 | S1 | D1 |
| 3–4 | C1 تسليم | U1 تسليم | S1 تسليم | D1 تسليم |
| 5–7 | C2 | U2 | S2 بدء | D2 |
| 8–10 | C3 | U2 تسليم | S2 | D2 تسليم |
| 11–12 | C4 | U3 بدء | S3 | D3 بدء |

---

## 7. المخاطر والقيود

| الخطر | الأثر | التخفيف |
|---|---|---|
| منصة بلا `CAP_SYS_ADMIN` | لا sandbox نواة، لا systemd حقيقي | وضع مزدوج + شفافية `--no-sandbox` + shim متوافق |
| حافة لا تدعم HTTP/3 | لا WebTransport | WebSocket + FEC + قنوات منطقية + QUIC عبر Tailscale |
| WebCodecs غير متاح (متصفح قديم) | لا فيديو | رسالة واضحة + دعم H.264 عبر MSE كبديل |
| فقدان حزم على 4G | تجمّد | FEC + NACK + keyframe cache + استئناف |
| حجم الصورة | بطء النشر | طبقات قليلة، حزم أساسية فقط، Flatpak للتطبيقات |
| الأمان (X11 `-ac`) | أي مستخدم محلي يرى العرض | Xauth + صلاحيات + 2FA + مراجعة دورية |
| `apt install` لحزم تعتمد على systemd | تفشل لأن `/usr` رابط رمزي (فحص merged-/usr في preinst) | تعطيل Recommends افتراضياً (منفّذ في v9) + `vdesk install` يمرّر `--no-install-recommends` + توثيق القيد؛ الحل الجذري عند توفّر صلاحيات: merged-/usr حقيقي أو وضع systemd الكامل |

---

## 8. المقاييس (KPIs)

- **الاتصال:** زمن العرض، RTT، fps، bitrate، زمن الاستئناف، فقدان مُستعاد.
- **الواجهة:** زمن أول إطار، زمن فتح اللوحة، FPS الواجهة.
- **النظام:** زمن الإقلاع (< 5s)، استهلاك CPU/ذاكرة الخدمات، وقت تشغيل بلا انقطاع.
- **التوزيعة:** حجم الصورة (< 1.3GB)، زمن التثبيت، نجاح الترحيلات.
- **الجودة:** تغطية الاختبارات، نجاح CI، عدد الأعطال لكل إصدار.

---

## 9. مصفوفة الاختبارات

| الاختبار | الأداة | التكرار |
|---|---|---|
| وحدة (pytest) | bridge، shim، session keeper، etc-persist | كل commit |
| agent smoke | ws_smoke + clip_smoke + test_palette | كل build |
| sandbox | Chromium كمستخدم vdesk بدون `--no-sandbox` | كل build |
| جلسة | snapshot/restore عبر restart | كل build |
| تخزين | ملفات عبر restart + حجم | كل build |
| واجهة | Playwright E2E (حافظة، ملفات، داشبورد، لوحة أوامر) | كل PR |
| ضغط | ws_bench (60fps، فقدان محاكى) | أسبوعي |
| أمان | فحص المنافذ، الكوكي، الصلاحيات | شهري |

---

## 10. الأولويات الفورية (أول 30 يوماً)

1. **تثبيت v9 على التطبيقات الثلاثة** والتحقق من `sandbox-mode` و`os-release` و`sudo`.
2. **i18n/RTL + معالج الإعداد الأول + Flatpak** (أعلى أثر على تجربة "لينكس حقيقي").
3. **VDS3 – المرحلة C1** (قنوات، ACK/NACK، keyframe cache، resume token) فوق WebSocket.
4. **ترقية الـ shim** (timers، journal filters، وحدات المستخدم).
5. **restic backup** إلى R2/B2 + زر استعادة في الإعدادات.

---

## 11. ملحق: ما تم تنفيذه في v9 (إجابة مباشرة على `--no-sandbox`)

1. **مستخدم حقيقي:** الجلسة والتطبيقات تعمل كـ `vdesk` (uid 1000) — انتهى رفض Chromium للعمل كـ root.
2. **فحص القدرات عند الدخول:** `xstartup` يكتب `$XDG_RUNTIME_DIR/sandbox-mode` = `userns` / `suid` / `none`.
3. **`vdesk-sandbox.service`:** يضبط `chrome-sandbox` إلى `root:root 4755`، ينشئ `/etc/chromium.d/50-vdesk-sandbox`، ويلف مشغّلات Chrome/Edge/Brave.
4. **Electron:** `ELECTRON_DISABLE_SANDBOX=1` يُصدَّر فقط عندما تكون النواة عاجزة.
5. **النتيجة:** التطبيقات تفتح من القائمة مباشرة بدون أي أعلام من المستخدم — مع بقاء الساندبوكس مفعّلاً على المنصات التي تسمح به.
