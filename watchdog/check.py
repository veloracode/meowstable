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
    Alerts are sent BEFORE the gist update and the update itself is
    failure-isolated (B3): a transient GitHub error can no longer
    swallow the one alert that matters most.
  * The gist is updated in place via the GitHub API (GIST_TOKEN,
    GIST_ID) and then read back and compared with what was rendered;
    a silent no-op PATCH is reported, not trusted. Unset = dry run:
    the rendered landing is printed instead.
  * Dead-man's switch: every run records a heartbeat in the watchdog
    state. When a run finds the previous heartbeat older than
    WATCHDOG_DEADMAN_SECONDS (default 36 h), it alerts once — the
    watchdog itself was silent (schedule disabled, token expired),
    which is exactly the failure that otherwise goes unnoticed. The
    workflow also commits a heartbeat file to its own repo weekly so
    GitHub's 60-day scheduled-workflow auto-disable never triggers.
  * Optional Railway credit watch: with RAILWAY_API_TOKEN,
    RAILWAY_PROJECT_ID and RAILWAY_CREDIT_LIMIT_USD set, the month's
    estimated usage is fetched from Railway's API and an alert fires
    (once per month) at ~80% of the limit. Unset or unmeasurable =
    no alert; the check never invents a number.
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
    WATCHDOG_DEADMAN_SECONDS
                    Heartbeat age that triggers the dead-man alert
                    (default 129600 = 36 h).
    RAILWAY_API_TOKEN / RAILWAY_PROJECT_ID / RAILWAY_CREDIT_LIMIT_USD
                    Optional Railway credit watch (see above).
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
    except (OSError, ValueError):
        # ValueError: a non-numeric port in a hand-edited state file
        # (B6) is a failed probe, not a crashed watchdog run.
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
    # Atomic (B8): write to a sibling temp file and os.replace, like
    # panel.py's persist_settings. A run killed mid-write must not
    # leave a truncated state file behind — read_json would fall back
    # to {} and reset every counter and the transition baseline.
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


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


def fetch_gist_file(token, gist_id, filename):
    """Read back one file of the gist. Returns its content, or None
    when it cannot be verified (missing file, truncated payload,
    non-string content). Transport errors raise, like patch_gist."""
    req = urllib.request.Request(
        f"https://api.github.com/gists/{gist_id}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "meowstable-watchdog",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    entry = (payload.get("files") or {}).get(filename) or {}
    if entry.get("truncated"):
        return None  # large files are not inlined by the API
    content = entry.get("content")
    return content if isinstance(content, str) else None


def railway_credit_used_usd():
    """Estimated Railway usage (USD) for the current month, or None
    when it cannot be measured. Opt-in via env: RAILWAY_API_TOKEN +
    RAILWAY_PROJECT_ID. Any transport error, auth failure or
    unexpected response shape returns None — the credit watch stays
    silent rather than inventing a number."""
    token = os.environ.get("RAILWAY_API_TOKEN")
    project = os.environ.get("RAILWAY_PROJECT_ID")
    if not token or not project:
        return None
    now = datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    query = {
        "query": (
            "query projectUsage($projectId: String!, "
            "$startDate: DateTime!, $endDate: DateTime!) { "
            "projectUsage(projectId: $projectId, startDate: $startDate, "
            "endDate: $endDate) { estimatedUsage } }"
        ),
        "variables": {
            "projectId": project,
            "startDate": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "endDate": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    }
    req = urllib.request.Request(
        "https://backboard.railway.app/graphql/v2",
        data=json.dumps(query).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "meowstable-watchdog",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    usage = ((payload.get("data") or {}).get("projectUsage") or {})
    total = 0.0
    found = False
    entries = usage.get("estimatedUsage")
    if isinstance(entries, (int, float)):
        return float(entries)
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict) and isinstance(
                    entry.get("estimatedValue"), (int, float)):
                total += float(entry["estimatedValue"])
                found = True
    return total if found else None


def env_float(name, default):
    try:
        return float(os.environ.get(name) or default)
    except (TypeError, ValueError):
        return default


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
    now_dt = datetime.now(timezone.utc)
    now = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    lane_checked = dict(state.get("lane_checked") or {})

    # Dead-man's switch: if the previous run's heartbeat is too old,
    # the watchdog itself was silent for that whole stretch (GitHub
    # disables scheduled workflows after 60 days without repository
    # activity; an expired token looks the same). Alert once per
    # silence; the flag clears as soon as a fresh heartbeat exists.
    deadman_line = None
    deadman_alerted = bool(persisted.get("_deadman_alerted"))
    prev_heartbeat = persisted.get("_heartbeat")
    if isinstance(prev_heartbeat, str) and prev_heartbeat:
        try:
            prev_dt = datetime.strptime(
                prev_heartbeat, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc)
            age = (now_dt - prev_dt).total_seconds()
            stale_after = env_float("WATCHDOG_DEADMAN_SECONDS", 36 * 3600)
            if age > stale_after:
                if not deadman_alerted:
                    deadman_alerted = True
                    deadman_line = (
                        "MeowStable watchdog: no completed run for "
                        f"~{int(age // 3600)}h before this one — the "
                        "scheduled checks were silent (workflow disabled? "
                        "token expired?). Check the Actions tab of the "
                        "watchdog repo.")
            else:
                deadman_alerted = False
        except ValueError:
            pass  # unparseable old heartbeat: just overwrite it below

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

    # Railway credit watch (optional, env-gated): alert once per
    # month when the month's estimated usage crosses ~80% of the
    # configured limit. Unmeasurable usage stays silent by design.
    credit_line = None
    credit_alerted = persisted.get("_credit_alert")
    if not isinstance(credit_alerted, str):
        credit_alerted = ""
    credit_limit = env_float("RAILWAY_CREDIT_LIMIT_USD", 0)
    if credit_limit > 0:
        used = railway_credit_used_usd()
        if used is None:
            print("watchdog: railway credit check configured but usage "
                  "unmeasurable; skipping", file=sys.stderr)
        elif used >= 0.8 * credit_limit:
            month = now_dt.strftime("%Y-%m")
            if credit_alerted != month:
                credit_alerted = month
                credit_line = (
                    f"MeowStable: Railway credit at ~{used:.2f} of "
                    f"{credit_limit:.2f} USD this month (>=80%) — a "
                    "leaked link or one heavy user can exhaust the "
                    "free credit; check the Railway dashboard.")

    state["status"] = new_status
    state["long_down"] = long_down
    state["lane_checked"] = lane_checked
    state["last_checked"] = now
    write_json(state_path, state)
    merged_status = dict(prev_status)
    merged_status.update(decided_map)
    write_json(watchdog_path, {**counters, "_status": merged_status,
                               "_up": up_counters, "_escalated": escalated,
                               "_heartbeat": now,
                               "_deadman_alerted": deadman_alerted,
                               "_credit_alert": credit_alerted})

    rendered = landing_gen.render(state)

    # Alerts go out BEFORE the gist update (B3): previously the PATCH
    # ran first with no error handling, so a transient GitHub failure
    # on the exact run an endpoint flipped down crashed the watchdog,
    # skipped the alert, and — the baseline already being persisted —
    # the transition was never re-detected. The alert was lost for
    # good. Now the PATCH is failure-isolated and verified.
    tg_token, tg_chat = os.environ.get("TG_BOT_TOKEN"), os.environ.get("TG_CHAT_ID")
    alert_lines = []
    if deadman_line:
        alert_lines.append(deadman_line)
    alert_lines += [
        f"MeowStable: {name} {old} -> {new}" for name, old, new in transitions
    ]
    alert_lines += [
        f"MeowStable: {name} still down after {counters.get(name, 0)} "
        "consecutive failed checks — the platform may have stopped "
        "restarting it; redeploy by hand"
        for name in escalations
    ]
    if credit_line:
        alert_lines.append(credit_line)
    if alert_lines and tg_token and tg_chat:
        try:
            send_telegram(tg_token, tg_chat, "\n".join(alert_lines))
        except Exception as exc:  # alerts must never fail the run
            print(f"watchdog: telegram alert failed: {exc}", file=sys.stderr)

    token, gist_id = os.environ.get("GIST_TOKEN"), os.environ.get("GIST_ID")
    if token and gist_id:
        # `or`, not .get(..., default): the workflow exports the var
        # even when the optional secret is unset, i.e. present-but-empty,
        # and an empty filename makes the gist API reject the PATCH.
        filename = os.environ.get("GIST_FILENAME") or "landing.md"
        try:
            status = patch_gist(token, gist_id, filename, rendered)
            print(f"watchdog: gist patched (HTTP {status})")
            # Read-back verification (missing-feature #5): a 200 from
            # the PATCH is not proof the gist carries the new page —
            # fetch it and compare before claiming success.
            try:
                current = fetch_gist_file(token, gist_id, filename)
                if current is None:
                    print("watchdog: gist read-back unverifiable "
                          "(missing or truncated file)")
                elif current != rendered:
                    print("watchdog: WARNING gist read-back mismatch — "
                          "the published landing does not match the "
                          "rendered page", file=sys.stderr)
                else:
                    print("watchdog: gist read-back verified")
            except Exception as exc:
                print(f"watchdog: gist read-back failed: {exc}",
                      file=sys.stderr)
        except Exception as exc:  # a failed publish must not fail the run
            print(f"watchdog: gist patch failed: {exc}", file=sys.stderr)
    else:
        print("watchdog: GIST_TOKEN/GIST_ID unset — dry run, landing follows")
        print(rendered)

    for name, old, new in transitions:
        print(f"watchdog: transition {name}: {old} -> {new}")
    for name in escalations:
        print(f"watchdog: escalation {name}: down for "
              f"{counters.get(name, 0)} consecutive runs — redeploy by hand")
    return 0


if __name__ == "__main__":
    sys.exit(main())
