#!/usr/bin/env python3
"""Generate the Markdown landing page for the proxy links gist.

Reads a small JSON state file (see landing_state.example.json), computes
the Telegram links from the core secret, and renders Markdown. The
watchdog (watchdog/check.py) refreshes the `status` / `last_checked`
fields of the same state file and re-renders this page into the gist, so
the gist URL never changes even when endpoints do.

Usage:
    python3 generate_landing.py [state.json] [-o out.md]

State fields:
    title           Page title.
    sponsor_channel e.g. "@BlueKnight_Net" (or "" to omit).
    native_host     Public host/IP of Lane A (Railway TCP proxy domain).
    native_port     Public port of Lane A (Railway TCP proxy port).
    core_secret     32 hex chars — the plain MTProxy secret.
    tls_domain      FakeTLS SNI domain used to build the ee link.
    web_fqdn        Lane B hostname (or "" to omit the WEB link).
    panel_url       Optional Railway HTTPS domain of the service; the
                    watchdog probes <panel_url>/health (alert-only,
                    never published on the landing page).
    support_handle  Optional Telegram handle/URL for user support
                    ("@name" or "https://t.me/name"); rendered on the
                    page so users know who to ask.
    status          {"native": "up"|"down"|"unknown", "web": ...}
    lane_checked    Optional per-lane ISO-8601 timestamps written by
                    the watchdog ({"native": ..., "web": ...}).
    long_down       Optional list of lanes down for a long stretch
                    (watchdog escalation); the page tells users the
                    operator may have to redeploy by hand.
    last_checked    ISO-8601 timestamp string (or "" if never checked).
"""
import json
import sys

STATUS_EMOJI = {"up": "🟢", "down": "🔴", "unknown": "⚪"}


def is_hex32(value):
    return (
        isinstance(value, str)
        and len(value) == 32
        and all(c in "0123456789abcdefABCDEF" for c in value)
    )


def valid_host(value):
    """Same rule as entrypoint.sh's valid_hostname: ASCII LDH labels.
    Keeps typos (spaces, '&', quotes) from silently publishing broken
    or misleading links."""
    if not isinstance(value, str) or not value or len(value) > 253:
        return False
    allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-"
    if any(c not in allowed for c in value):
        return False
    return all(
        label and not label.startswith("-") and not label.endswith("-")
        for label in value.split(".")
    )


def valid_port(value):
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return 1 <= value <= 65535
    if isinstance(value, str) and value.isdigit():
        return 1 <= int(value) <= 65535
    return False


def build_links(state):
    secret = state.get("core_secret", "")
    if not is_hex32(secret):
        raise ValueError("core_secret must be exactly 32 hex characters")
    secret = secret.lower()
    host = state.get("native_host", "")
    port = state.get("native_port", "")
    tls_domain = state.get("tls_domain", "")
    links = {}
    if host and port:
        if not valid_host(host):
            raise ValueError(f"native_host is not a valid hostname/IP: {host!r}")
        if not valid_port(port):
            raise ValueError(f"native_port is not a valid port: {port!r}")
        if not tls_domain:
            raise ValueError(
                "tls_domain is required to build the ee (FakeTLS) link"
            )
        if not valid_host(tls_domain):
            raise ValueError(f"tls_domain is not a valid hostname: {tls_domain!r}")
        hex_domain = tls_domain.encode("utf-8").hex()
        ee_value = "ee" + secret + hex_domain
        links["ee"] = (
            f"tg://proxy?server={host}&port={port}&secret=" + ee_value
        )
        links["dd"] = (
            f"tg://proxy?server={host}&port={port}&secret=dd{secret}"
        )
    web_fqdn = state.get("web_fqdn", "")
    if web_fqdn:
        if not valid_host(web_fqdn):
            raise ValueError(f"web_fqdn is not a valid hostname: {web_fqdn!r}")
        # Root WEB links keep the legacy hex secret form ("dd" + secret);
        # Telemt prints the authoritative link at startup — if they ever
        # disagree, trust Telemt's output.
        links["web"] = f"tg://webproxy?server={web_fqdn}&secret=dd{secret}"
    return links


WEB_HONESTY_LABEL = "اسپانسر روی لینک WEB تضمینی نیست"


def _sponsor_url(channel):
    name = str(channel or "").lstrip("@")
    return f"https://t.me/{name}" if name else ""


def _support_url(handle):
    handle = str(handle or "").strip()
    if not handle:
        return ""
    if handle.startswith("http://") or handle.startswith("https://"):
        return handle
    return "https://t.me/" + handle.lstrip("@")


def render(state):
    links = build_links(state)
    status = state.get("status") or {}
    lane_checked = state.get("lane_checked") or {}
    title = state.get("title") or "Proxy"
    lines = [f"# {title}", ""]

    # 1) Status first — a returning user with a dead link wants this
    #    before anything else.
    def status_line(key, label):
        value = status.get(key, "unknown")
        line = f"- {STATUS_EMOJI.get(value, '⚪')} **{label}** — {value}"
        checked = lane_checked.get(key) or ""
        if checked:
            line += f" · last checked: {checked}"
        return line

    lines.append("## Status")
    lines.append(status_line("native", "Native proxy (all Telegram apps)"))
    if "web" in links:
        lines.append(status_line("web", "WEB proxy (Desktop, Android & iOS)"))
    last_checked = state.get("last_checked", "")
    if last_checked:
        lines.append(f"- Last checked: {last_checked}")
    long_down = state.get("long_down") or []
    if long_down:
        lines.append("")
        lines.append(
            "⚠️ The proxy has been down for a long stretch. We know and "
            "are on it — if it stays like this, the operator has to "
            "redeploy the service by hand, so please be patient."
        )
    lines.append("")

    # 2) The recommended link, then one card per lane.
    lines.append("## Connect")
    lines.append("")
    if "ee" in links:
        lines.append("**✅ Recommended — FakeTLS (works in all Telegram apps):**")
        lines.append("")
        lines.append(f"`{links['ee']}`")
        lines.append("")
        lines.append(
            "Note: the ee (FakeTLS) link needs an up-to-date Telegram "
            "app (Desktop 6.7.2+, Android 12.6.4+). If it does not "
            "connect, update Telegram to the latest version first."
        )
        lines.append("")
        lines.append("**Fallback — secure mode (dd):**")
        lines.append("")
        lines.append(f"`{links['dd']}`")
        lines.append("")
    if "web" in links:
        lines.append("**WEB type (Desktop / Android / iOS):**")
        lines.append("")
        lines.append(f"`{links['web']}`")
        lines.append("")
        lines.append(f"⚠️ {WEB_HONESTY_LABEL} — برای اسپانسر، لینک اصلی را بده.")
        lines.append("")

    # 2b) Per-ISP lane ordering (Dec 2026 field data, MahsaNet):
    # blocking mechanics differ per ISP — connection resets on
    # MCI/TCI/Shatel, non-TLS replies on Irancell/Asiatech, silent
    # drops on Rightel — and Cloudflare's CDN is throttled on every
    # ISP, so the WEB lane is the fallback, never the first choice.
    lines.append("<details>")
    lines.append("<summary>کدام لینک برای اینترنت من بهتر است؟</summary>")
    lines.append("")
    lines.append("قاعده کلی برای همه: **اول لینک نیتیو (ee)**، اگر نشد **dd**، و **WEB آخرین انتخاب** است؛ چون CDN کلودفلر روی همه اپراتورها کند و فشرده می‌شود، WEB معمولاً وصل می‌شود ولی ممکن است وسط کار بایستد — مخصوصاً برای فایل و ویدیو.")
    lines.append("")
    lines.append("- **همراه اول (MCI):** قطع‌کردن معمولاً با ریست (RST) است؛ اگر ee وصل نشد چند دقیقه صبر کنید و دوباره بزنید، یا dd را امتحان کنید.")
    lines.append("- **ایرانسل (Irancell):** گاهی پاسخ جعلی غیر-TLS برمی‌گردد یا روی IPv6 اتصال بی‌صدا قطع می‌شود؛ در تنظیمات APN فقط IPv4 را بگذارید و نیتیو را دوباره امتحان کنید.")
    lines.append("- **مخابرات (TCI):** مثل همراه اول ریست می‌زند؛ اگر یک SNI جواب نداد، لینک ee با SNI دیگر را از همین صفحه بردارید.")
    lines.append("- **شاتل (Shatel):** ریست می‌زند؛ نیتیو اول، و اگر مرد WEB را روی دسکتاپ تست کنید.")
    lines.append("- **آسیاتک (Asiatech):** پاسخ غیر-TLS و تایم‌اوت روی کلودفلر زیاد است؛ WEB روی آسیاتک ضعیف‌ترین گزینه است — نیتیو را در اولویت بگذارید.")
    lines.append("- **رایتل (Rightel):** قطع‌شدن بی‌صداست (نه ریست، نه خطا)؛ صبر کنید و چند بار دوباره تلاش کنید.")
    lines.append("")
    lines.append("</details>")
    lines.append("")

    # 3) Troubleshooting, collapsed so the page stays short.
    lines.append("<details>")
    lines.append("<summary>وصل نشد؟</summary>")
    lines.append("")
    lines.append("۱. **تلگرام را به‌روز کنید** — لینک ee با تلگرام قدیمی کار نمی‌کند (دسکتاپ ۶.۷.۲+، اندروید ۱۲.۶.۴+).")
    lines.append("۲. **لینک تازه را از همین صفحه بردارید** — لینک‌های قدیمی ذخیره‌شده ممکن است مرده باشند؛ این صفحه همیشه تازه‌ترین لینک را دارد.")
    lines.append("۳. **لاین دیگر را امتحان کنید** — اگر ee وصل نشد dd را بزنید، و لینک WEB را هم تست کنید.")
    lines.append("۴. **وضعیت بالای صفحه را ببینید** — اگر همه لاین‌ها قرمزند، مشکل از سرویس است، نه از گوشی شما؛ کمی صبر کنید و دوباره همین صفحه را باز کنید.")
    lines.append("۵. **تماس صوتی/تصویری** با هیچ پروکسی MTProtoای کار نمی‌کند؛ برای تماس، پروکسی را موقتاً خاموش کنید.")
    lines.append("")
    lines.append("</details>")
    lines.append("")

    # 4) Sponsor channel + support handle.
    sponsor = state.get("sponsor_channel", "")
    if sponsor:
        lines.append(
            f"Supported by {sponsor} — you may see the channel pinned "
            "while connected. That is the sponsor slot, not a hack."
        )
        lines.append("")
        lines.append(f"[📣 {sponsor}]({_sponsor_url(sponsor)})")
        lines.append("")
    support = str(state.get("support_handle", "") or "").strip()
    if support:
        lines.append(f"پشتیبانی: [{support}]({_support_url(support)})")
        lines.append("")

    lines.append("---")
    lines.append("If a link stops working, check this page first — it is")
    lines.append("updated automatically and always carries the fresh links.")
    lines.append("")
    return "\n".join(lines)


def main(argv):
    out_path = None
    positional = []
    args = argv[1:]
    i = 0
    while i < len(args):
        if args[i] == "-o" and i + 1 < len(args):
            out_path = args[i + 1]
            i += 2
        else:
            positional.append(args[i])
            i += 1
    state_path = positional[0] if positional else "landing_state.json"
    with open(state_path, "r", encoding="utf-8") as fh:
        state = json.load(fh)
    text = render(state)
    if out_path:
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
