/*
 * vdesk web client i18n — English source strings are the dictionary keys.
 * Usage: t('Connected'), t('Deleted {n} items', {n: 3})
 * Switching language updates <html lang/dir> and every [data-i18n*] node,
 * then fires the "vdesk:lang" event so dynamic views re-render.
 */
(() => {
  'use strict';

  const AR = {
    // shell
    'cloud desktop': 'سطح مكتب سحابي',
    'Command palette': 'لوحة الأوامر',
    'Logout': 'تسجيل الخروج',
    'Remote desktop': 'سطح المكتب البعيد',
    'Drop files or folders to upload': 'أفلت الملفات أو المجلدات للرفع',
    'They go to the folder open in the Files panel': 'ستُرفع إلى المجلد المفتوح في لوحة الملفات',
    'Clipboard': 'الحافظة',
    'Clipboard history': 'سجل الحافظة',
    'Files': 'الملفات',
    'File manager': 'مدير الملفات',
    'Settings': 'الإعدادات',
    'Settings & connection': 'الإعدادات والاتصال',
    'Apps': 'التطبيقات',
    'Applications': 'التطبيقات',
    'Fullscreen': 'ملء الشاشة',
    'Fullscreen (F11)': 'ملء الشاشة (F11)',
    'Close panel': 'إغلاق اللوحة',
    'Connecting…': 'جارٍ الاتصال…',
    'Connecting to desktop…': 'جارٍ الاتصال بسطح المكتب…',
    'Negotiating H.264 stream over WebSocket': 'جارٍ تجهيز بث H.264 عبر WebSocket',
    'Reload': 'إعادة التحميل',
    'vdesk requires JavaScript and WebCodecs (H.264) support.': 'vdesk يحتاج JavaScript ودعم WebCodecs (H.264).',
    'Sign out': 'تسجيل الخروج',
    'Connection quality — open the dashboard': 'جودة الاتصال — افتح لوحة القياس',
    'Cancel': 'إلغاء',
    'Sort': 'ترتيب',
    'Path': 'المسار',
    'Unknown server error': 'خطأ غير معروف من الخادم',
    'Put this back on the clipboard (desktop + computer)': 'أعد هذا النص إلى الحافظة (السطح + جهازك)',
    'Paste into the focused desktop window': 'الصقه في النافذة النشطة على سطح المكتب',
    'Launch {name}': 'تشغيل {name}',
    'Backup failed: {err}': 'فشل النسخ الاحتياطي: {err}',
    'Delete {name}?': 'حذف {name}؟',

    // clipboard
    'Direct Ctrl+C / Ctrl+V is always on': 'النسخ واللصق المباشر (Ctrl+C / Ctrl+V) مفعّل دائمًا',
    'Clear history': 'مسح السجل',
    'Type or paste text here to send it to the desktop…': 'اكتب أو الصق نصًا هنا لإرساله إلى سطح المكتب…',
    'Send to desktop': 'إرسال إلى سطح المكتب',
    'Copies from the desktop and from this browser will show up here.': 'ستظهر هنا النصوص المنسوخة من سطح المكتب ومن هذا المتصفح.',
    'Copy': 'نسخ',
    'Paste': 'لصق',
    'Desktop': 'سطح المكتب',
    'Browser': 'المتصفح',
    'just now': 'الآن',
    '{n}s ago': 'منذ {n} ث',
    '{n}m ago': 'منذ {n} د',
    '{n}h ago': 'منذ {n} س',
    '{n}d ago': 'منذ {n} ي',
    'Pasted from history': 'تم اللصق من السجل',
    'Copied from history': 'تم النسخ من السجل',
    'Nothing to send': 'لا يوجد ما يُرسل',
    'Not connected': 'غير متصل',
    'Sent to the desktop clipboard': 'تم الإرسال إلى حافظة سطح المكتب',
    'Clipboard history cleared': 'تم مسح سجل الحافظة',
    'Synced from desktop · {n} chars': 'تمت المزامنة من السطح · {n} حرفًا',
    'Sent to desktop · {n} chars': 'تم الإرسال إلى السطح · {n} حرفًا',
    'Clipboard text is large — pasted the first 128 KB': 'النص كبير — تم لصق أول 128 كيلوبايت',
    'Clipboard is not available in this browser': 'الحافظة غير متاحة في هذا المتصفح',
    'Browser blocked clipboard access — allow it for this site, then paste again': 'المتصفح منع الوصول للحافظة — اسمح بهذا الموقع ثم أعد اللصق',

    // files
    'Parent folder': 'المجلد الأعلى',
    'Refresh': 'تحديث',
    'Upload files': 'رفع ملفات',
    'Upload folder': 'رفع مجلد',
    'New folder': 'مجلد جديد',
    'Filter this folder…': 'تصفية هذا المجلد…',
    'Name': 'الاسم',
    'Size': 'الحجم',
    'Modified': 'آخر تعديل',
    '0 selected': '0 محدد',
    '{n} selected': '{n} محدد',
    'Delete': 'حذف',
    'Clear': 'إلغاء التحديد',
    'This folder is empty': 'هذا المجلد فارغ',
    'Nothing matches "{q}"': 'لا نتائج لـ "{q}"',
    'Cannot read {path} — {err}': 'تعذّر قراءة {path} — {err}',
    'folder': 'المجلد',
    'unavailable': 'غير متاح',
    'Delete "{name}" from the desktop?': 'حذف "{name}" من سطح المكتب؟',
    'Delete {n} items from the desktop?': 'حذف {n} عناصر من سطح المكتب؟',
    'Deleted 1 item': 'تم حذف عنصر واحد',
    'Deleted {n} items': 'تم حذف {n} عناصر',
    'Delete failed: {err}': 'فشل الحذف: {err}',
    'New name': 'الاسم الجديد',
    'Renamed to {name}': 'تمت إعادة التسمية إلى {name}',
    'Rename failed: {err}': 'فشلت إعادة التسمية: {err}',
    'Folder name': 'اسم المجلد',
    'Folder created': 'تم إنشاء المجلد',
    'Could not create folder': 'تعذّر إنشاء المجلد',
    'Downloading {name}': 'جارٍ تنزيل {name}',
    'saved': 'تم الحفظ',
    'failed': 'فشل',
    'cancelled': 'أُلغي',
    'Uploaded {name}': 'تم رفع {name}',
    'Upload failed: {name} — {err}': 'فشل رفع {name} — {err}',

    // settings
    'Stream quality': 'جودة البث',
    'Auto': 'تلقائي',
    'High': 'عالية',
    'Balanced': 'متوازنة',
    'Low': 'منخفضة',
    'Show live stats in the toolbar': 'إظهار الإحصائيات الحية في الشريط',
    'Connection': 'الاتصال',
    'RTT': 'زمن الاستجابة',
    'Bitrate': 'معدل البت',
    'Quality': 'الجودة',
    'Round trip': 'زمن الذهاب والعودة',
    'Server fps': 'إطارات الخادم',
    'Encode': 'الترميز',
    'Send queue': 'طابور الإرسال',
    'Transport': 'النقل',
    'Target': 'الهدف',
    'Ack lag': 'تأخر الإقرار',
    'Reconnect now': 'إعادة الاتصال الآن',
    'Resolution': 'الدقة',
    'Codec': 'الترميز',
    'Agent': 'العميل',
    'Session': 'الجلسة',
    'Shortcuts': 'الاختصارات',
    'Copy from desktop → your computer': 'نسخ من السطح → جهازك',
    'Paste your computer → desktop': 'لصق من جهازك → السطح',
    'Terminal copy / paste': 'نسخ / لصق في الطرفية',
    'Drag & drop': 'السحب والإفلات',
    'Upload files or folders': 'رفع الملفات أو المجلدات',
    'Interface': 'الواجهة',
    'Language': 'اللغة',
    'English': 'English',
    'العربية': 'العربية',
    'System': 'النظام',
    'Operating system': 'نظام التشغيل',
    'User': 'المستخدم',
    'Hostname': 'اسم الجهاز',
    'Timezone': 'المنطقة الزمنية',
    'Keyboard': 'لوحة المفاتيح',
    'Sandbox': 'العزل الأمني',
    'Flatpak': 'Flatpak',
    'Disk': 'القرص',
    'Memory': 'الذاكرة',
    'Uptime': 'مدة التشغيل',
    'Image': 'الصورة',
    'Run setup wizard': 'تشغيل معالج الإعداد',
    'Backups': 'النسخ الاحتياطية',
    'Create backup': 'إنشاء نسخة احتياطية',
    'No backups yet': 'لا توجد نسخ احتياطية بعد',
    'Backup started': 'بدأ إنشاء النسخة الاحتياطية',
    'Backup deleted': 'تم حذف النسخة الاحتياطية',
    'Backup running…': 'جارٍ إنشاء النسخة…',
    'Enabled': 'مفعّل',
    'Unavailable': 'غير متاح',

    // apps
    'Search apps…': 'ابحث عن تطبيق…',
    'No applications found': 'لا توجد تطبيقات',
    'Loading apps…': 'جارٍ تحميل التطبيقات…',
    'Launching {name}…': 'جارٍ تشغيل {name}…',
    'Could not launch {name}: {err}': 'تعذّر تشغيل {name}: {err}',
    'Refresh apps': 'تحديث التطبيقات',

    // status / quality
    'Reconnecting…': 'جارٍ إعادة الاتصال…',
    'Negotiating…': 'جارٍ التفاوض…',
    'Disconnected': 'غير متصل',
    'Connected': 'متصل',
    'Offline': 'دون اتصال',
    'Measuring': 'جارٍ القياس',
    'Excellent': 'ممتاز',
    'Good': 'جيد',
    'Fair': 'متوسط',
    'Poor': 'ضعيف',
    'Negotiating': 'جارٍ التفاوض',
    'Desktop unavailable': 'سطح المكتب غير متاح',
    'WebSocket is not available': 'WebSocket غير متاح',
    'This browser cannot open the desktop stream.': 'هذا المتصفح لا يستطيع فتح بث سطح المكتب.',
    'WebCodecs is not available': 'WebCodecs غير متاح',
    'This browser cannot decode the H.264 desktop stream. Use a recent Chrome, Edge, Firefox or Safari.': 'هذا المتصفح لا يستطيع فك ترميز بث H.264. استخدم إصدارًا حديثًا من Chrome أو Edge أو Firefox أو Safari.',

    // palette
    'Type a command or search clipboard history…': 'اكتب أمرًا أو ابحث في سجل الحافظة…',
    'navigate': 'تنقل',
    'run': 'تشغيل',
    'close': 'إغلاق',
    'Open clipboard history': 'فتح سجل الحافظة',
    'Open files': 'فتح الملفات',
    'Open apps': 'فتح التطبيقات',
    'Open settings & connection': 'فتح الإعدادات والاتصال',
    'Toggle fullscreen': 'تبديل ملء الشاشة',
    'Stream quality: {mode}': 'جودة البث: {mode}',
    'Clear clipboard history': 'مسح سجل الحافظة',
    'Copy connection diagnostics': 'نسخ تشخيصات الاتصال',
    'Paste: {text}': 'لصق: {text}',
    'No matching command': 'لا يوجد أمر مطابق',
    'Diagnostics copied to your clipboard': 'تم نسخ التشخيصات إلى حافظتك',
    'Quality: {mode}': 'الجودة: {mode}',
    'panel': 'لوحة',
    'stream': 'بث',
    'clipboard': 'الحافظة',
    'debug': 'تشخيص',
    'desktop': 'سطح المكتب',
    'browser': 'المتصفح',
    'Run setup wizard': 'تشغيل معالج الإعداد',

    // setup wizard
    'Welcome to vdesk OS': 'مرحبًا بك في vdesk OS',
    'Let\'s set up your desktop': 'لنُعدّ سطح المكتب الخاص بك',
    'Region & keyboard': 'المنطقة ولوحة المفاتيح',
    'Account': 'الحساب',
    'Done': 'تم',
    'Back': 'رجوع',
    'Next': 'التالي',
    'Skip': 'تخطي',
    'Finish': 'إنهاء',
    'Keyboard layout': 'تخطيط لوحة المفاتيح',
    'Change password (optional)': 'تغيير كلمة المرور (اختياري)',
    'Current password': 'كلمة المرور الحالية',
    'New password': 'كلمة المرور الجديدة',
    'Confirm password': 'تأكيد كلمة المرور',
    'Leave blank to keep the current password': 'اتركه فارغًا للإبقاء على كلمة المرور الحالية',
    'Password changed': 'تم تغيير كلمة المرور',
    'Passwords do not match': 'كلمتا المرور غير متطابقتين',
    'Password too short (min 4 characters)': 'كلمة المرور قصيرة جدًا (4 أحرف على الأقل)',
    'Wrong current password': 'كلمة المرور الحالية غير صحيحة',
    'Setup complete': 'اكتمل الإعداد',
    'Your desktop is ready. You can change these settings later from Settings.': 'سطح المكتب جاهز. يمكنك تغيير هذه الإعدادات لاحقًا من الإعدادات.',
    'Step {n} of {total}': 'الخطوة {n} من {total}',
    'Applying…': 'جارٍ التطبيق…',
    'Applied': 'تم التطبيق',
    'Could not apply settings': 'تعذّر تطبيق الإعدادات',
    'Choose the interface language': 'اختر لغة الواجهة',
    'Pick your timezone and keyboard layout': 'اختر منطقتك الزمنية وتخطيط لوحة المفاتيح',
    'Device name': 'اسم الجهاز',
    'Use the default': 'استخدم الافتراضي',
    'Sandbox status': 'حالة العزل الأمني',
  };

  const LANGS = [
    { code: 'en', label: 'English' },
    { code: 'ar', label: 'العربية' },
  ];

  const state = { lang: 'en' };

  function detect() {
    try {
      const saved = localStorage.getItem('vdesk.lang');
      if (saved === 'en' || saved === 'ar') return saved;
    } catch (e) { /* ignore */ }
    try {
      if ((navigator.language || '').toLowerCase().startsWith('ar')) return 'ar';
    } catch (e) { /* ignore */ }
    return 'en';
  }

  function t(text, vars) {
    let out = text;
    if (state.lang !== 'en') {
      const dict = AR;
      if (Object.prototype.hasOwnProperty.call(dict, text)) out = dict[text];
    }
    if (vars) {
      out = out.replace(/\{(\w+)\}/g, (m, key) => (Object.prototype.hasOwnProperty.call(vars, key) ? String(vars[key]) : m));
    }
    return out;
  }

  function apply() {
    document.documentElement.lang = state.lang;
    document.documentElement.dir = state.lang === 'ar' ? 'rtl' : 'ltr';
    document.title = t('vdesk — Cloud Desktop');
    document.querySelectorAll('[data-i18n]').forEach((el) => {
      el.textContent = t(el.dataset.i18n);
    });
    document.querySelectorAll('[data-i18n-title]').forEach((el) => {
      el.title = t(el.dataset.i18nTitle);
    });
    document.querySelectorAll('[data-i18n-aria]').forEach((el) => {
      el.setAttribute('aria-label', t(el.dataset.i18nAria));
    });
    document.querySelectorAll('[data-i18n-placeholder]').forEach((el) => {
      el.placeholder = t(el.dataset.i18nPlaceholder);
    });
    document.querySelectorAll('[data-i18n-html]').forEach((el) => {
      el.innerHTML = t(el.dataset.i18nHtml);
    });
  }

  function setLang(lang) {
    if (lang !== 'en' && lang !== 'ar') lang = 'en';
    state.lang = lang;
    try { localStorage.setItem('vdesk.lang', lang); } catch (e) { /* ignore */ }
    apply();
    window.dispatchEvent(new CustomEvent('vdesk:lang', { detail: { lang } }));
  }

  state.lang = detect();
  window.t = t;
  window.VDSK_I18N = {
    t,
    apply,
    setLang,
    detect,
    languages: LANGS,
    get lang() { return state.lang; },
    has: (text) => Object.prototype.hasOwnProperty.call(AR, text),
  };
})();
