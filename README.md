# ⚠️ MOVED — این پروژه منتقل شده است

**MeowStable now lives at https://github.com/veloracode/meowway** — a fork of
Diana's Meowway, where development continues. This repository is kept for
history only; please use the new home.

**MeowStable به https://github.com/veloracode/meowway منتقل شده** —
فورکی از Meowway دیانا که توسعه آنجا ادامه دارد. این ریپو فقط برای
سابقه نگه داشته می‌شود؛ لطفاً از خانه‌ی جدید استفاده کنید.

---

# MeowStable

[![Release](https://img.shields.io/github/v/release/veloracode/meowstable)](https://github.com/veloracode/meowstable/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Telemt](https://img.shields.io/badge/Telemt-3.5.17-blue.svg)](https://github.com/telemt/telemt/releases/tag/3.5.17)
[![Tests](https://img.shields.io/badge/tests-local%20suite%20passing-brightgreen.svg)](tests/)

**یک کیت کوچک و صادقانه برای اجرای پروکسی شخصی MTProto تلگرام روی هاست رایگان** — طراحی‌شده برای اینکه *بالا بماند* و وقتی هاست رایگان سرویس را کشت (که می‌کشد)، *در چند دقیقه از نو ساخته شود*.

**برای کیست؟** برای یک مدیر و چند کاربر مشخص — خانواده، دوستان یا اعضای یک کانال — که یک پروکسی پایدار و قابل‌مدیریت می‌خواهند؛ نه برای فهرست‌های عمومی پروکسی. محدودیت‌های صادقانه‌اش را همین پایین، قبل از شروع، بخوانید.

MeowStable دور [Telemt](https://github.com/telemt/telemt) (نسخه 3.5.17، با چک‌سام پین‌شده و راستی‌آزمایی هنگام دانلود) می‌پیچد و این‌ها را اضافه می‌کند:

- **پنل مدیریت فارسی و راست‌چین** — بدون هیچ وابستگی خارجی؛ فونت و همه‌چیز داخل خود فایل است.
- **مدیریت کاربر جدا (تازه در v5)** — برای هر نفر: سکرت جدا، سقف حجم (کلی/روزانه/هفتگی/ماهانه)، انقضا، سقف اتصال و IP، سقف سرعت، لینک‌های ee/dd جدا و **صفحه شخصی کاربر** (لینک + QR + حجم باقی‌مانده) با توکن غیرقابل‌حدس.
- **اسپانسر کانال (BlueKnight و هر کانال دیگر)** — تگ تبلیغاتی در پنل + ویزارد قدم‌به‌قدم راه‌اندازی: SNI ← اسپانسر ← ثبت در ‎@MTProxybot‎ ← تست با حساب غیرعضو.
- **چرخش SNI بدون بیرون‌ماندن کاربرها** — دامنه قدیمی در فهرست اضافه می‌ماند و لینک‌های قبلی زنده می‌مانند.
- **صفحه ثابت (لندینگ) در گیست گیت‌هاب** — تنها لینکی که کاربرها نگه می‌دارند؛ واچ‌داگ هر ۳۰ دقیقه لینک‌های تازه را همان‌جا می‌گذارد.
- **لاین دوم WEB** از مسیر ورکر کلودفلر، برای روزهایی که مسیر اصلی بسته است.
- **امنیت پنل** — ورود دومرحله‌ای TOTP (اختیاری)، پشتیبان کامل رمزنگاری‌شده (تنظیمات + کاربران + سکرت اصلی)، و ران‌بوک بازسازی اضطراری زیر ۱۵ دقیقه.

[![Deploy on Railway](https://railway.com/button.svg)](https://railway.com/new/template?template=https://github.com/veloracode/meowstable)

## چرا MeowStable؟ مقایسه با یک ستاپ معمولی تک‌لینکی

| | ستاپ معمولی (یک لینک برای همه) | MeowStable |
| --- | --- | --- |
| لینک لو برود | همه با همان لینک وصل‌اند؛ چاره فقط عوض‌کردن سکرت و قطع‌شدن همه است | هر کاربر سکرت جدا دارد؛ فقط همان یکی چرخانده/حذف می‌شود |
| سقف حجم و انقضا | ندارد — یک نفر می‌تواند همه پهنای باند را بخورد | برای هر کاربر: حجم، دوره، انقضا، سقف اتصال/IP/سرعت (از API خود Telemt) |
| هاست سرویس را بکشد | همه‌چیز از صفر، با دست و از حافظه | پشتیبان رمزنگاری‌شده + ران‌بوک بازسازی؛ کاربرها از همان لینک لندینگ برمی‌گردند |
| SNI بسته شود | همه لینک‌های ee می‌میرند تا لینک تازه به تک‌تک افراد برسد | دامنه قدیمی در فهرست چرخش می‌ماند؛ لینک تازه خودکار روی لندینگ می‌نشیند |
| اسپانسر کانال | دستی، پرخطا، و معمولاً ناتمام (Set promotion جا می‌افتد) | ویزارد چهارقدمه داخل پنل با دکمه‌های کپی مقادیر ثبت و چک‌لیست صادقانه تست |
| وضعیت سرویس | «کار نمی‌کنه» و حدس و گمان | دکتر سلامت داخل پنل، نمودار ترافیک، واچ‌داگ بیرونی با هشدار و مکانیزم هشدارِ سکوت (dead-man's switch) |
| اعتماد به باینری | دانلود بدون بررسی | Telemt پین‌شده با sha256 هر چهار معماری؛ باینری قبل از اجرا راستی‌آزمایی می‌شود |

## معماری

```
                        ┌────────────────────────────────────────────┐
   اپ‌های تلگرام        │  سرویس Railway (Dockerfile + entrypoint)  │
   ── ee/dd نیتیو ────► │  TCP proxy ─► Telemt :3128                 │
   (لاین A)             │  دامنه HTTPS ─► panel.py :$PORT            │
                        └────────────────────────────────────────────┘
   تلگرام (دسکتاپ/موبایل) ┌──────────────────────────────────────────┐
   ── WEB (لاین B) ──►  │  ورکر کلودفلر (پایان TLS)                  │
                        │    ─► دامنه HTTPS Railway ─► panel.py      │
                        │    ─► شنونده WEB Telemt :18080             │
                        └────────────────────────────────────────────┘

   کاربر همیشه فقط یک لینک را باز می‌کند: صفحه لندینگ گیست.
   واچ‌داگ GitHub Actions (هر ۳۰ دقیقه) ── PATCH ──► گیست.
```

ایده اصلی یکی است: **لینک‌ها می‌میرند؛ صفحه لندینگ نباید بمیرد.** هاست بن می‌کند، پورت عوض می‌شود، SNI بسته می‌شود — آدرس گیست تنها چیزی است که کاربر نگه می‌دارد و واچ‌داگ محتوایش را تازه نگه می‌دارد.

## شروع سریع

به ترتیب **[docs/SETUP.md](docs/SETUP.md)** را انجام دهید: دیپلوی Railway (متغیرها، TCP Proxy روی 3128، دامنه HTTPS)، لندینگ گیست، ورکر WEB، واچ‌داگ، ثبت اسپانسر و تست واقعی‌اش، چرخش SNI و ران‌بوک بازسازی. اگر سرویس آماده‌ای دارید، SETUP بخش 1b ساخت «تمپلیت Railway» از همان دیپلوی را هم در پنج دقیقه توضیح می‌دهد.

## اعتماد و امنیت

- چک‌سام‌های Telemt 3.5.17 برای هر چهار فایل انتشار رسمی در `entrypoint.sh` پین شده‌اند (از فایل‌های رسمی محاسبه شده‌اند؛ باینری x86_64 اجرا و نسخه‌اش تأیید شده) و دانلود همیشه با آن‌ها راستی‌آزمایی می‌شود. `REQUIRE_SHA=1` همچنان در دسترس است.
- مدل تهدید، فهرست سکرت‌ها، شرح صادقانه طرح رمزنگاری پشتیبان (ساخت کتابخانه استاندارد پایتون است، نه یک AEAD استانداردشده) و محدودیت‌های شناخته‌شده: **[SECURITY.md](SECURITY.md)**.
- پنل فقط کتابخانه استاندارد پایتون است؛ هیچ پکیج شخص ثالثی نصب نمی‌شود و هیچ تله‌متری‌ای وجود ندارد.

## محدودیت‌های صادقانه

- **هاست رایگان قابل پس‌گرفتن است.** قوانین Railway پروکسی را ممنوع می‌کند؛ کلودفلر قبلاً رله‌های ورکر را بسته است؛ هر پلن رایگانی در این طراحی می‌تواند عوض شود یا برود. جواب MeowStable بازسازی سریع و تمرین‌شده است — نه مخفی‌کاری و نه وعده.
- **تضمین طول عمر نیست.** هیچ گزارش منتشرشده‌ای از یک MTProxy رایگان که ۳+ ماه دست‌نخورده زنده مانده باشد پیدا نکردیم. نگه‌داری می‌خواهد.
- **اسپانسر روی لاین نیتیو مطمئن است**؛ روی WEB بهترین‌تلاش است (بهترین تلاش = گاهی می‌رسد، گاهی نه).
- **مقیاس شخصی است:** یک مدیر و چند کاربر، نه لیست عمومی پروکسی.
- قطعی سراسری اینترنت، هر طراحی‌ای در این کلاس را می‌خواباند.

## نقشه مخزن

| مسیر | چیست |
| --- | --- |
| `Dockerfile`, `entrypoint.sh`, `panel.py`, `panel_ui.html` | ایمیج لاین A: دانلود Telemt پین‌شده، ساخت `telemt.toml` از env و فایل‌های پنل، سرویس `/health` + رله WEB + پنل |
| `telemt.toml.example` | کانفیگ مرجع حاشیه‌نویسی‌شده (اسکیمای Telemt 3.5.17) |
| `railway.json` | کانفیگ Railway (بیلد Dockerfile + هلس‌چک `/health`) — جایگزین `railway.toml` قبلی |
| `worker/` | ورکر کلودفلر لاین B + راهنمای دیپلوی |
| `landing/` | سازنده صفحه لندینگ + قالب فایل وضعیت |
| `watchdog/`, `.github/workflows/watchdog.yml` | چک سلامت زمان‌بندی‌شده + به‌روزرسانی گیست |
| `decoy/` | وب‌سایت کوچک و باورپذیری که هر دو لاین پشتش پنهان می‌شوند |
| `docs/SETUP.md`, `docs/REDEPLOY.md` | چک‌لیست راه‌اندازی + ران‌بوک بازسازی اضطراری |
| `SECURITY.md`, `CHANGELOG.md` | مدل امنیتی و حدود صادقانه + تاریخچه نسخه‌ها |
| `tests/` | تست‌های محلی — `tests/run_all.sh` |

## مجوز

کد خود MeowStable **MIT** است (`LICENSE`). **Telemt MIT نیست** — هنگام دیپلوی از مخزن خودش دانلود می‌شود و تحت مجوز خودش می‌ماند؛ این کیت چیزی از Telemt را بازتوزیع نمی‌کند.

---

## English summary

**MeowStable** is a small, honest kit for running a *personal* Telegram MTProto proxy on free hosting, built to *stay up* and to be *rebuildable in minutes* when a free host kills it. It wraps [Telemt](https://github.com/telemt/telemt) 3.5.17 (pinned, sha256-verified for all four release assets) with:

- a Persian RTL admin panel (stdlib-only Python, zero third-party packages, zero telemetry),
- **per-user management (new in v5):** individual secrets, byte quotas (total/daily/weekly/monthly), expiry, connection/IP/rate limits via Telemt's own Control API, per-user ee/dd links and a token-gated personal page (links + QR + remaining quota),
- a guided setup wizard (SNI → sponsor → @MTProxybot registration → non-subscriber test) for the sponsored channel,
- SNI rotation that keeps old ee links alive, a gist-hosted landing page users bookmark once, a Cloudflare Worker WEB lane, an external watchdog with a dead-man's switch,
- optional panel TOTP 2FA and a passphrase-encrypted full backup (settings + users + core secret) with a sub-15-minute panic-rebuild runbook (`docs/REDEPLOY.md`).

Deploy: the button above starts Railway's repo-import flow; then follow `docs/SETUP.md`. Security model and honest limits: `SECURITY.md`. Changelog: `CHANGELOG.md`. License: MIT for the kit; Telemt remains under its own license and is downloaded at deploy time, never redistributed.
