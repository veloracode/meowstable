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
    status          {"native": "up"|"down"|"unknown", "web": ...}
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
        # Root WEB links keep the legacy hex secret form ("dd" + secret);
        # Telemt prints the authoritative link at startup — if they ever
        # disagree, trust Telemt's output.
        links["web"] = f"tg://webproxy?server={web_fqdn}&secret=dd{secret}"
    return links


def render(state):
    links = build_links(state)
    status = state.get("status") or {}
    title = state.get("title") or "Proxy"
    lines = [f"# {title}", ""]

    def status_line(key, label):
        value = status.get(key, "unknown")
        return f"- {STATUS_EMOJI.get(value, '⚪')} **{label}** — {value}"

    lines.append("## Status")
    lines.append(status_line("native", "Native proxy (all Telegram apps)"))
    if "web" in links:
        lines.append(status_line("web", "WEB proxy (Telegram Desktop)"))
    last_checked = state.get("last_checked", "")
    if last_checked:
        lines.append(f"- Last checked: {last_checked}")
    lines.append("")

    lines.append("## Connect")
    lines.append("")
    if "ee" in links:
        lines.append("**Recommended (FakeTLS):**")
        lines.append("")
        lines.append(f"`{links['ee']}`")
        lines.append("")
        lines.append("Fallback (secure mode):")
        lines.append("")
        lines.append(f"`{links['dd']}`")
        lines.append("")
    if "web" in links:
        lines.append("**Telegram Desktop (WEB type):**")
        lines.append("")
        lines.append(f"`{links['web']}`")
        lines.append("")

    sponsor = state.get("sponsor_channel", "")
    if sponsor:
        lines.append(
            f"Supported by {sponsor} — you may see the channel pinned "
            "while connected. That is the sponsor slot, not a hack."
        )
        lines.append("")

    lines.append("---")
    lines.append("If a link stops working, check this page first — it is")
    lines.append("updated automatically and always carries the fresh links.")
    lines.append("")
    return "\n".join(lines)


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("-")]
    out_path = None
    if "-o" in argv:
        out_path = argv[argv.index("-o") + 1]
    state_path = args[0] if args else "landing_state.json"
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
