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
    check(state["sponsor_channel"] in text, "sponsor channel mentioned")

    minimal = {"core_secret": secret, "native_host": "h.example", "native_port": 1,
               "tls_domain": "www.microsoft.com"}
    text = gen.render(minimal)
    check("webproxy" not in text, "WEB section omitted without web_fqdn")

    try:
        gen.build_links({"core_secret": "nope"})
        check(False, "invalid core_secret raises")
    except ValueError:
        check(True, "invalid core_secret raises")

    if failures:
        print(f"test_landing: {len(failures)} FAILURE(S)")
        return 1
    print("test_landing: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
