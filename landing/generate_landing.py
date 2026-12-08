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
        lines.append(
            "Note: the ee (FakeTLS) link needs an up-to-date Telegram "
            "app (Desktop 6.7.2+, Android 12.6.4+). If it does not "
            "connect, update Telegram to the latest version first."
        )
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
