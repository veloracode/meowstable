#!/usr/bin/env python3
"""MeowStable watchdog (stdlib only).

Runs on a schedule (see .github/workflows/watchdog.yml), checks the
proxy endpoints, and republishes the gist landing page with fresh
status. Design rules:

  * An endpoint is marked "down" only after 2 CONSECUTIVE failed runs,
    so one flaky check never alarms users. Fail counters persist in a
    small state file (WATCHDOG_STATE).
  * Recovery is damped the same way: an endpoint decided "down" flips
    back to "up" only after 2 consecutive successful runs, so a
    flapping endpoint does not spam up/down transitions.
  * After 6 consecutive failed runs the alert escalates (once) to the
    "redeploy by hand" wording and the landing state gains a
    `long_down` list — the platform may have stopped restarting the
    service, and no automation here can fix that.
  * The panel check prefers the panel's deep health endpoint
    (/health/deep: is the Telemt Control API itself alive?) and falls
    back to the shallow /health on panels too old to have it.
  * Status transitions (up->down, down->up) optionally trigger a
    Telegram alert (TG_BOT_TOKEN + TG_CHAT_ID); unset = no alerts.
  * The gist is updated in place via the GitHub API (GIST_TOKEN,
    GIST_ID). Unset = dry run: the rendered landing is printed instead.
  * Exit code stays 0 when endpoints are down (that is data, not a
    watchdog failure) and non-zero only for operational errors.

Environment:
    LANDING_STATE   Path to the landing state JSON
                    (default: <repo>/landing/landing_state.json).
    WATCHDOG_STATE  Path to the watchdog state JSON: fail counters plus
                    the last decided status per endpoint (the transition
                    baseline; the landing state's own status block is
                    treated as stale input).
                    (default: <repo>/watchdog_state.json).
    GIST_TOKEN      GitHub token with gist scope.
    GIST_ID         Id of the landing gist.
    GIST_FILENAME   File inside the gist to replace (default landing.md).
    TG_BOT_TOKEN    Optional Telegram bot token for alerts.
    TG_CHAT_ID      Optional Telegram chat id for alerts.
"""
import http.client
import importlib.util
import json
import os
import socket
import ssl
import sys
import urllib.request
from urllib.parse import urlparse
from datetime import datetime, timezone

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAIL_THRESHOLD = 2
RECOVERY_THRESHOLD = 2
LONG_DOWN_THRESHOLD = 6
TIMEOUT = 8


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


landing_gen = load_module(
    "generate_landing", os.path.join(REPO_ROOT, "landing", "generate_landing.py")
)


# --- probes -----------------------------------------------------------------

def tcp_check(host, port):
    """True if a TCP connection can be established."""
    try:
        with socket.create_connection((host, int(port)), timeout=TIMEOUT):
            return True
    except OSError:
        return False


def http_check(url, expect_status=200):
    """True if an HTTP(S) GET returns expect_status."""
    try:
        parts = urlparse(url)
        if parts.scheme == "https":
            conn = http.client.HTTPSConnection(
                parts.hostname, parts.port, timeout=TIMEOUT,
                context=ssl.create_default_context())
        else:
            # NOTE: HTTPConnection has no `context` parameter; passing
            # one raises TypeError, which the blanket except below would
            # silently turn into "down" for every plain-http URL.
            conn = http.client.HTTPConnection(
                parts.hostname, parts.port, timeout=TIMEOUT)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        conn.request("GET", path, headers={"User-Agent": "meowstable-watchdog"})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        return resp.status == expect_status
    except Exception:
        return False


def mtproto_handshake_probe(host, port, secret_hex=None):
    """Placeholder for a real MTProto handshake probe.

    A definitive probe would open a connection and perform the first
    step of the MTProxy handshake (obfuscated2 init, or a FakeTLS
    ClientHello carrying the ee secret) and verify the server's reply
    shape. That needs the core secret and careful protocol code; the
    shipped baseline is TCP + HTTP liveness, which catches dead hosts,
    dead ports and dead panels — the failures this kit actually sees.
    Return None = "no verdict", so callers fall back to tcp_check.
    """
    return None


def check_native(state):
    host, port = state.get("native_host"), state.get("native_port")
    if not host or not port:
        return None
    verdict = mtproto_handshake_probe(host, port, state.get("core_secret"))
    if verdict is not None:
        return verdict
    return tcp_check(host, port)


def check_web(state):
    fqdn = state.get("web_fqdn")
    if not fqdn:
        return None
    # Public face of Lane B: TLS + the Worker answering at all. The
    # Worker serves the decoy with 200 for /, so this proves the
    # hostname, certificate and Worker are alive (not the full carrier).
    return http_check(f"https://{fqdn}/", 200)


def http_json(url):
    """GET a URL and parse a JSON object body. Returns (status, obj);
    obj is None when the body is not a JSON object, and (None, None)
    on any transport error."""
    try:
        parts = urlparse(url)
        if parts.scheme == "https":
            conn = http.client.HTTPSConnection(
                parts.hostname, parts.port, timeout=TIMEOUT,
                context=ssl.create_default_context())
        else:
            conn = http.client.HTTPConnection(
                parts.hostname, parts.port, timeout=TIMEOUT)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        conn.request("GET", path, headers={"User-Agent": "meowstable-watchdog"})
        resp = conn.getresponse()
        raw = resp.read()
        status = resp.status
        conn.close()
    except Exception:
        return None, None
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return status, None
    return status, obj if isinstance(obj, dict) else None


def check_panel(state):
    url = state.get("panel_url")
    if not url:
        return None
    base = url.rstrip("/")
    # Deep health first (S3): /health/deep reports whether the Telemt
    # Control API itself answers — a wedged engine behind a live panel
    # is down here even though the shallow /health still answers 200.
    # Panels too old to have the endpoint answer non-JSON (or 404);
    # fall back to the shallow check for those.
    _, obj = http_json(base + "/health/deep")
    if obj is not None and isinstance(obj.get("engine_api"), bool):
        return obj["engine_api"]
    return http_check(base + "/health", 200)


CHECKS = {"native": check_native, "web": check_web, "panel": check_panel}


# --- state handling -----------------------------------------------------------

def read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")


# --- side effects -------------------------------------------------------------

def patch_gist(token, gist_id, filename, content):
    body = json.dumps({"files": {filename: {"content": content}}}).encode()
    req = urllib.request.Request(
        f"https://api.github.com/gists/{gist_id}",
        data=body,
        method="PATCH",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "meowstable-watchdog",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status


def send_telegram(token, chat_id, text):
    body = json.dumps({"chat_id": chat_id, "text": text}).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status


# --- main ---------------------------------------------------------------------

def main():
    state_path = os.environ.get(
        "LANDING_STATE", os.path.join(REPO_ROOT, "landing", "landing_state.json")
    )
    watchdog_path = os.environ.get(
        "WATCHDOG_STATE", os.path.join(REPO_ROOT, "watchdog_state.json")
    )
    state = read_json(state_path, None)
    if state is None:
        print(f"watchdog: cannot read landing state at {state_path}", file=sys.stderr)
        return 1

    persisted = read_json(watchdog_path, {})
    counters = {
        k: v for k, v in persisted.items() if isinstance(v, int)
    }
    # The last DECIDED statuses ride in the same persisted file (under
    # "_status"). They are the transition baseline: in the GitHub
    # Actions deployment the landing state file is rewritten from a
    # secret on every run, so its `status` block is stale input, and
    # comparing against it would re-fire the same transition (and the
    # same Telegram alert) on every single run.
    prev_status = persisted.get("_status")
    if not isinstance(prev_status, dict):
        prev_status = {}
    prev_up = persisted.get("_up")
    if not isinstance(prev_up, dict):
        prev_up = {}
    up_counters = {k: v for k, v in prev_up.items() if isinstance(v, int)}
    escalated = persisted.get("_escalated")
    if not isinstance(escalated, list):
        escalated = []
    old_status = dict(state.get("status") or {})
    new_status = dict(old_status)
    transitions = []
    escalations = []
    long_down = []
    decided_map = {}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lane_checked = dict(state.get("lane_checked") or {})

    for name, fn in CHECKS.items():
        result = fn(state)
        if result is None:
            continue  # endpoint not configured
        baseline = prev_status.get(name, old_status.get(name, "unknown"))
        if result:
            counters[name] = 0
            up_counters[name] = up_counters.get(name, 0) + 1
            # Flap damping: a decided "down" needs RECOVERY_THRESHOLD
            # consecutive successes before it is published as "up"
            # again; anything else would flap the landing and alerts.
            if baseline == "down" and up_counters[name] < RECOVERY_THRESHOLD:
                decided = "down"
            else:
                decided = "up"
            if decided == "up" and name in escalated:
                escalated.remove(name)
        else:
            up_counters[name] = 0
            counters[name] = counters.get(name, 0) + 1
            decided = "down" if counters[name] >= FAIL_THRESHOLD else baseline
            if (counters[name] >= LONG_DOWN_THRESHOLD and decided == "down"
                    and name not in escalated):
                escalated.append(name)
                escalations.append(name)
        decided_map[name] = decided
        if decided != baseline:
            transitions.append((name, baseline, decided))
        if name in ("native", "web"):  # panel is alert-only, not published
            new_status[name] = decided
            lane_checked[name] = now
            if name in escalated:
                long_down.append(name)

    state["status"] = new_status
    state["long_down"] = long_down
    state["lane_checked"] = lane_checked
    state["last_checked"] = now
    write_json(state_path, state)
    merged_status = dict(prev_status)
    merged_status.update(decided_map)
    write_json(watchdog_path, {**counters, "_status": merged_status,
                               "_up": up_counters, "_escalated": escalated})

    rendered = landing_gen.render(state)

    token, gist_id = os.environ.get("GIST_TOKEN"), os.environ.get("GIST_ID")
    if token and gist_id:
        # `or`, not .get(..., default): the workflow exports the var
        # even when the optional secret is unset, i.e. present-but-empty,
        # and an empty filename makes the gist API reject the PATCH.
        filename = os.environ.get("GIST_FILENAME") or "landing.md"
        status = patch_gist(token, gist_id, filename, rendered)
        print(f"watchdog: gist patched (HTTP {status})")
    else:
        print("watchdog: GIST_TOKEN/GIST_ID unset — dry run, landing follows")
        print(rendered)

    tg_token, tg_chat = os.environ.get("TG_BOT_TOKEN"), os.environ.get("TG_CHAT_ID")
    alert_lines = [
        f"MeowStable: {name} {old} -> {new}" for name, old, new in transitions
    ]
    alert_lines += [
        f"MeowStable: {name} still down after {counters.get(name, 0)} "
        "consecutive failed checks — the platform may have stopped "
        "restarting it; redeploy by hand"
        for name in escalations
    ]
    if alert_lines and tg_token and tg_chat:
        try:
            send_telegram(tg_token, tg_chat, "\n".join(alert_lines))
        except Exception as exc:  # alerts must never fail the run
            print(f"watchdog: telegram alert failed: {exc}", file=sys.stderr)

    for name, old, new in transitions:
        print(f"watchdog: transition {name}: {old} -> {new}")
    for name in escalations:
        print(f"watchdog: escalation {name}: down for "
              f"{counters.get(name, 0)} consecutive runs — redeploy by hand")
    return 0


if __name__ == "__main__":
    sys.exit(main())
