#!/usr/bin/env python3
"""Landing generator test: render the example state and check the links."""
import importlib.util
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "generate_landing", os.path.join(ROOT, "landing", "generate_landing.py")
)
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)

failures = []


def check(cond, label):
    print(("  ok  " if cond else " FAIL ") + label)
    if not cond:
        failures.append(label)


def main():
    with open(os.path.join(ROOT, "landing", "landing_state.example.json")) as fh:
        state = json.load(fh)
    links = gen.build_links(state)
    secret = state["core_secret"]
    hex_domain = state["tls_domain"].encode().hex()
    expected_ee_suffix = "secret=" + "ee" + secret + hex_domain
    check(links["ee"].endswith(expected_ee_suffix),
          "ee link = ee + secret + hex(tls_domain)")
    check(links["dd"].endswith(f"secret=dd{secret}"), "dd link = dd + secret")
    check(links["web"] == f"tg://webproxy?server={state['web_fqdn']}&secret=dd{secret}",
          "web link built from web_fqdn")
    check(f"server={state['native_host']}&port={state['native_port']}" in links["ee"],
          "native host/port in links")

    text = gen.render(state)
    check(state["title"] in text, "title rendered")
    check(links["ee"] in text and links["web"] in text, "links in markdown")
    check("up-to-date Telegram" in text and "6.7.2" in text,
          "ee link carries the update-your-Telegram note (A6)")
    check(state["sponsor_channel"] in text, "sponsor channel mentioned")

    print("test_landing: onboarding layout (steal #10/#17/#11)")
    check(text.index("## Status") < text.index("## Connect"),
          "status section comes before connect")
    check(text.index("Recommended") < text.index("Fallback"),
          "recommended ee link before the dd fallback")
    check(gen.WEB_HONESTY_LABEL in text,
          "WEB card carries the sponsor honesty label (#17)")
    check("وصل نشد؟" in text and "<details>" in text,
          "troubleshooting accordion present")
    check("https://t.me/BlueKnight_Net" in text,
          "sponsor channel button links to t.me")
    check(state["support_handle"] in text,
          "support handle rendered (#11)")

    lane_state = dict(state)
    lane_state["lane_checked"] = {"native": "2026-12-08T00:00:00Z"}
    lane_state["long_down"] = ["native"]
    lane_text = gen.render(lane_state)
    check("2026-12-08T00:00:00Z" in lane_text,
          "per-lane last-checked timestamp rendered")
    check("down for a long stretch" in lane_text,
          "long-down escalation line rendered")

    bare = {"core_secret": secret, "native_host": "h.example",
            "native_port": 1, "tls_domain": "www.microsoft.com"}
    bare_text = gen.render(bare)
    check("پشتیبانی" not in bare_text,
          "support line omitted without support_handle")

    minimal = {"core_secret": secret, "native_host": "h.example", "native_port": 1,
               "tls_domain": "www.microsoft.com"}
    text = gen.render(minimal)
    check("webproxy" not in text, "WEB section omitted without web_fqdn")

    try:
        gen.build_links({"core_secret": "nope"})
        check(False, "invalid core_secret raises")
    except ValueError:
        check(True, "invalid core_secret raises")

    try:
        gen.build_links({"core_secret": secret, "native_host": "h.example",
                         "native_port": 443, "tls_domain": ""})
        check(False, "missing tls_domain raises (no silent broken ee link)")
    except ValueError:
        check(True, "missing tls_domain raises (no silent broken ee link)")

    for bad, label in (
        ({"native_host": "evil host&x=1", "native_port": 443,
          "tls_domain": "www.microsoft.com"}, "host with space/& raises"),
        ({"native_host": "h.example", "native_port": "443&callback=x",
          "tls_domain": "www.microsoft.com"}, "port with injected param raises"),
        ({"native_host": "h.example", "native_port": 70000,
          "tls_domain": "www.microsoft.com"}, "port above 65535 raises"),
        ({"native_host": "h.example", "native_port": 443,
          "tls_domain": "bad domain"}, "tls_domain with space raises"),
        ({"web_fqdn": "bad/fqdn"}, "web_fqdn with slash raises"),
    ):
        bad_state = {"core_secret": secret}
        bad_state.update(bad)
        try:
            gen.build_links(bad_state)
            check(False, label)
        except ValueError:
            check(True, label)

    # Regression: `-o` must work in either position relative to the
    # state path (the old parser took the -o value AS the state path).
    import subprocess
    import tempfile
    tmp = tempfile.mkdtemp()
    state_file = os.path.join(tmp, "state.json")
    with open(state_file, "w") as fh:
        json.dump(state, fh)
    script = os.path.join(ROOT, "landing", "generate_landing.py")
    for argv, label in (
        (["-o", os.path.join(tmp, "a.md"), state_file], "-o before state path"),
        ([state_file, "-o", os.path.join(tmp, "b.md")], "-o after state path"),
    ):
        proc = subprocess.run([sys.executable, script] + argv,
                              capture_output=True, text=True, timeout=30)
        out_file = argv[1] if argv[0] == "-o" else argv[2]
        check(proc.returncode == 0 and os.path.exists(out_file),
              f"CLI {label} works")

    if failures:
        print(f"test_landing: {len(failures)} FAILURE(S)")
        return 1
    print("test_landing: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
