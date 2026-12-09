#!/usr/bin/env python3
"""MeowStable panel server (stdlib only).

Railway gives a service exactly one public HTTP port ($PORT). This process
owns it and does four small jobs:

  * GET /health            -> 200 "ok" (Railway healthcheck target)
  * decoy origin :18081    -> serves the static decoy site on loopback;
                              Telemt's WEB decoy (http_upstream) points here
  * /panel + /api/*        -> the admin panel (see below)
  * everything else        -> relayed verbatim to Telemt's loopback WEB
                              listener (WEB_RELAY_PORT), adding a single
                              X-Forwarded-For address, as Telemt's WEB
                              guide requires of its TLS terminator.

Admin panel
-----------
Enabled only when PANEL_PASSWORD is set; without it /panel answers 503
and the API is disabled (/health and the relay are unaffected). Login
issues an HttpOnly session cookie (in-memory sessions, simple per-IP
rate limit on failed logins, constant-time password comparison).

The panel reads its effective configuration from the environment, with
one override layer: settings saved through the UI are written to
panel-settings.json in the data dir. entrypoint.sh applies that file
ONCE at container start (before its own validation) and renames it to
panel-settings.applied.json, so:

  * panel-settings.json present  -> changes are pending a restart
  * only .applied.json present   -> changes are live in the engine

The panel never restarts Telemt itself. After a settings save it asks
Telemt's loopback Control API ([server.api], TELEMT_API_PORT) to hot
reload (POST /v1/system/reload) and answers applied_via="reload" when
that succeeds; on any failure it falls back to
{"restart_required": true} and the operator restarts the service.
The same API feeds /panel/api/status with real engine numbers
(/v1/stats/summary + /v1/stats/users); when it is unreachable the
status falls back to a plain TCP probe and says so (stats_source).
Settings can be exported/imported as JSON via
/panel/api/settings/export|import (the export never contains the core
USER_SECRET). /panel/api/version compares the pinned TELEMT_VERSION
with the latest GitHub release — only when the operator clicks the
check button in the UI; nothing polls in the background.

Round v3 additions: the panel is also the engine's canary — a
background thread polls the Control API /v1/health and, after a boot
grace period plus several consecutive failures, exits the process
non-zero so entrypoint.sh tears the service down and the platform
restarts it (disabled with PANEL_CANARY=0). A second thread snapshots
/v1/stats/summary every few minutes into a bounded JSONL history on
the data dir, served at /panel/api/history for the dashboard chart.
/health/deep exposes booleans only (engine API, WEB configured,
settings pending) for the watchdog. /panel/api/doctor runs the
on-demand health checklist. Settings gained tls_domains (extra SNI
domains; one ee link per domain), support_handle and the sponsor
checklist ticks; EXTRA_SECRETS env users get their own link cards.

Round v4: the decoy bind can no longer kill the panel (B1); a valid
non-object JSON body gets a 400 instead of a hung request (B2); the
canary clock starts at first engine contact with a generous boot
timeout (B4); expired sessions/login fails are swept periodically;
panel responses carry nosniff and the UI a strict CSP; /panel/api/
status exposes the built-in SNI rotation pool (sni_pool).

The default Telemt WEB carrier is "https" (plain HTTP requests + long
polling), which this simple relay supports. WebSocket carriers are NOT
relayed here; they would need a terminator that preserves Upgrade headers
end-to-end (see worker/README.md).

Only the method and the query-free path are logged (to stderr): WEB
capabilities and session material travel in query strings and cookies,
so neither is ever logged.
"""
import base64
import binascii
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import socket
import struct
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STARTED_AT = time.time()

PANEL_PORT = int(os.environ.get("PANEL_PORT", os.environ.get("PORT", "8080")))
WEB_RELAY_PORT = int(os.environ.get("WEB_RELAY_PORT", "18080"))
MTPROXY_PORT = int(os.environ.get("MTPROXY_PORT", "3128"))
DECOY_DIR = os.environ.get("DECOY_DIR", "/app/decoy")
# The decoy origin port must match the upstream entrypoint.sh writes
# into telemt.toml (127.0.0.1:18081); the env override exists so tests
# can run several panels on one host without colliding.
DECOY_PORT = int(os.environ.get("DECOY_PORT", "18081"))

PANEL_PASSWORD = os.environ.get("PANEL_PASSWORD", "")
PANEL_UI_FILE = os.environ.get(
    "PANEL_UI_FILE",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "panel_ui.html"),
)
TELEMT_VERSION = os.environ.get("TELEMT_VERSION", "3.5.17")
USER_SECRET = os.environ.get("USER_SECRET", "").lower()

# Telemt Control API: loopback only (entrypoint.sh binds [server.api]
# to 127.0.0.1 with a loopback whitelist). TELEMT_API_PORT must match
# the port entrypoint.sh wrote into telemt.toml. When TELEMT_API_TOKEN
# is set, entrypoint.sh writes it as the API's auth_header and every
# request below sends it as a Bearer Authorization header.
TELEMT_API_PORT = int(os.environ.get("TELEMT_API_PORT", "9277"))
TELEMT_API_TOKEN = os.environ.get("TELEMT_API_TOKEN", "")
TELEMT_API_TIMEOUT = 2.0

# Canary (S2): poll /v1/health every CANARY_INTERVAL seconds; only
# failures after CANARY_GRACE seconds of uptime count; CANARY_STRIKES
# consecutive counted failures exit the process non-zero. Disable with
# PANEL_CANARY=0 (e.g. panel-only local runs).
CANARY_ENABLED = os.environ.get("PANEL_CANARY", "1") != "0"
CANARY_INTERVAL = float(os.environ.get("PANEL_CANARY_INTERVAL", "30"))
CANARY_GRACE = float(os.environ.get("PANEL_CANARY_GRACE", "120"))
CANARY_STRIKES = int(os.environ.get("PANEL_CANARY_STRIKES", "5"))
# The canary clock starts at the FIRST successful engine contact, not
# at panel start (B4): the entrypoint starts the panel before an
# unbounded Telemt download, so a slow download must not look like a
# wedged engine. If the engine has NEVER answered after this generous
# boot window, the boot itself is wedged and strikes count anyway.
CANARY_BOOT_TIMEOUT = float(os.environ.get("PANEL_CANARY_BOOT_TIMEOUT", "900"))

# Traffic history (S5): one summary snapshot every HISTORY_INTERVAL
# seconds into a JSONL ring on the data dir, capped at
# HISTORY_MAX_POINTS points (~7 days at the default 5-minute cadence).
HISTORY_INTERVAL = float(os.environ.get("PANEL_HISTORY_INTERVAL", "300"))
HISTORY_MAX_POINTS = int(os.environ.get("PANEL_HISTORY_MAX_POINTS", "2016"))
HISTORY_FILE_NAME = "traffic-history.jsonl"
# Manual version check only (A9): the operator clicks, we fetch once.
LATEST_RELEASE_URL = os.environ.get(
    "TELEMT_LATEST_URL",
    "https://api.github.com/repos/telemt/telemt/releases/latest")

SESSION_COOKIE = "ms_session"
SESSION_TTL = 8 * 3600
LOGIN_WINDOW = 300          # seconds
LOGIN_MAX_FAILS = 5         # per IP per window

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade",
}

# MTProto carrier frames are small; this cap only stops a client from
# making the relay buffer an unbounded request body in memory.
MAX_BODY_BYTES = 64 * 1024 * 1024
MAX_API_BODY_BYTES = 64 * 1024


def is_true(value):
    return str(value or "").strip().lower() in ("true", "1", "yes")


def is_hex32(value):
    return bool(re.fullmatch(r"[0-9a-fA-F]{32}", value or ""))


def valid_hostname(name):
    """Mirror of entrypoint.sh valid_hostname: ASCII labels of letters,
    digits and hyphens joined by dots; no empty labels; labels may not
    start or end with a hyphen; max 253 chars."""
    if not name or len(name) > 253:
        return False
    if name.startswith(".") or name.endswith(".") or ".." in name:
        return False
    for label in name.split("."):
        if not label or label.startswith("-") or label.endswith("-"):
            return False
        if not re.fullmatch(r"[A-Za-z0-9-]+", label):
            return False
    return True


def parse_domain_list(value):
    """Normalize an SNI extras list: accepts a list or a comma string,
    trims blanks, drops invalid entries and duplicates. Validation for
    user input lives in validate_settings; this is for env baselines
    (entrypoint.sh already validated those) and stored settings."""
    if isinstance(value, str):
        items = value.split(",")
    elif isinstance(value, (list, tuple)):
        items = [str(v) for v in value]
    else:
        return []
    out = []
    for item in items:
        item = item.strip()
        if item and valid_hostname(item) and "." in item and item not in out:
            out.append(item)
    return out


def valid_slug(name):
    """Mirror of entrypoint.sh valid_slug for EXTRA_SECRETS names."""
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", name or ""))


def parse_extra_secrets(value):
    """Parse the EXTRA_SECRETS env ("name:secret,...") into a list of
    {"name", "secret"} dicts. Invalid entries are skipped: entrypoint.sh
    refuses to boot on them, so anything reaching the panel is valid;
    skipping here only protects panel-only local runs."""
    out = []
    for pair in str(value or "").split(","):
        pair = pair.strip()
        if not pair or ":" not in pair:
            continue
        name, secret = pair.split(":", 1)
        name = name.strip()
        secret = secret.strip().lower()
        if valid_slug(name) and name != "user" and is_hex32(secret):
            if all(u["name"] != name for u in out):
                out.append({"name": name, "secret": secret})
    return out


EXTRA_USERS = parse_extra_secrets(os.environ.get("EXTRA_SECRETS", ""))

# Telegram usernames: 5-32 chars, letters/digits/underscore, starting
# with a letter. Accepts "@name", "t.me/name" or "https://t.me/name"
# and normalizes to "@name"; "" stays "" (feature off).
_SUPPORT_HANDLE_RE = re.compile(
    r"^(?:https?://)?(?:t\.me/)?@?([A-Za-z][A-Za-z0-9_]{4,31})$")


def normalize_support_handle(value):
    """Return the normalized "@name" form, "" for empty input, or None
    when the value is not a plausible Telegram username/URL."""
    value = str(value or "").strip()
    if not value:
        return ""
    match = _SUPPORT_HANDLE_RE.match(value)
    if not match:
        return None
    return "@" + match.group(1)


# Built-in FakeTLS SNI rotation pool (v4): vetted candidates the
# operator can add to tls_domains with one click in Settings when the
# current SNI dies on an ISP. Every entry serves real TLS 1.3 with a
# valid certificate and does not redirect. No SNI can be validated
# from outside Iran (Dec 2026 research), so the notes stay generic:
# the operator's in-country test decides which one works per ISP.
SNI_POOL = [
    {"domain": "www.microsoft.com",
     "note": "پیش‌فرض فعلی کیت؛ انتخاب محافظه‌کارانه"},
    {"domain": "www.apple.com",
     "note": "کاندید چرخش؛ روی اپراتور خودتان تست کنید"},
    {"domain": "www.amazon.com",
     "note": "کاندید چرخش؛ روی اپراتور خودتان تست کنید"},
    {"domain": "dl.google.com",
     "note": "هاست دانلود گوگل؛ کاندید چرخش"},
    {"domain": "www.wikipedia.org",
     "note": "سبک و پایدار؛ کاندید چرخش"},
    {"domain": "github.com",
     "note": "کاندید چرخش؛ روی بعضی نت‌ها ممکن است کند باشد"},
]


def data_dir():
    """Mirror of entrypoint.sh: DATA_DIR env, else /data when writable,
    else /app/data."""
    chosen = os.environ.get("DATA_DIR", "/data")
    try:
        os.makedirs(chosen, exist_ok=True)
        if os.access(chosen, os.W_OK):
            return chosen
    except OSError:
        pass
    fallback = "/app/data"
    os.makedirs(fallback, exist_ok=True)
    return fallback


def settings_paths():
    override = os.environ.get("PANEL_SETTINGS_FILE", "")
    if override:
        return override, override + ".applied"
    base = data_dir()
    return (os.path.join(base, "panel-settings.json"),
            os.path.join(base, "panel-settings.applied.json"))


def load_saved_settings():
    """Return (pending, applied): two dicts (possibly empty). Pending
    settings were saved in the UI but not yet consumed by entrypoint.sh;
    applied ones were consumed at the last container start."""
    pending_path, applied_path = settings_paths()
    result = []
    for path in (pending_path, applied_path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            result.append(data if isinstance(data, dict) else {})
        except (OSError, ValueError):
            result.append({})
    return result[0], result[1]


def effective_settings():
    """Environment baseline, overridden by applied settings, overridden
    by pending settings (newest wins). Also reports whether a restart is
    required for the running engine to pick the pending values up."""
    pending, applied = load_saved_settings()
    eff = {
        "sponsor_enabled": is_true(os.environ.get("SPONSOR_ENABLED", "false")),
        "ad_tag": os.environ.get("AD_TAG", "").lower(),
        "tls_domain": os.environ.get("TLS_DOMAIN", "www.microsoft.com"),
        "tls_domains": parse_domain_list(os.environ.get("TLS_DOMAINS", "")),
        "web_enabled": is_true(os.environ.get("WEB_ENABLED", "false")),
        "web_fqdn": os.environ.get("WEB_FQDN", ""),
        "unknown_sni_mask": is_true(os.environ.get("UNKNOWN_SNI_MASK", "false")),
        "support_handle": normalize_support_handle(
            os.environ.get("SUPPORT_HANDLE", "")) or "",
        "promotion_done": False,
        "sponsor_tested": False,
    }
    for layer in (applied, pending):
        for key in eff:
            if key in layer and layer[key] not in (None, ""):
                eff[key] = layer[key]
    eff["ad_tag"] = str(eff["ad_tag"]).lower()
    eff["tls_domains"] = [
        d for d in parse_domain_list(eff["tls_domains"])
        if d != eff["tls_domain"]
    ]
    eff["support_handle"] = normalize_support_handle(
        eff["support_handle"]) or ""
    eff["promotion_done"] = bool(eff["promotion_done"])
    eff["sponsor_tested"] = bool(eff["sponsor_tested"])
    eff["restart_required"] = bool(pending)
    return eff


def validate_settings(data):
    """Normalize + validate a settings payload. Shared by the settings
    save endpoint and settings import, so both enforce identical rules.
    Returns (settings, errors); settings is complete only when errors
    is empty."""
    sponsor_enabled = bool(data.get("sponsor_enabled", False))
    web_enabled = bool(data.get("web_enabled", False))
    unknown_sni_mask = bool(data.get("unknown_sni_mask", False))
    ad_tag = str(data.get("ad_tag", "") or "").strip().lower()
    tls_domain = str(data.get("tls_domain", "") or "").strip()
    web_fqdn = str(data.get("web_fqdn", "") or "").strip()

    errors = []
    if ad_tag and not is_hex32(ad_tag):
        errors.append("ad_tag must be exactly 32 hex characters (from @MTProxybot)")
    if sponsor_enabled and not ad_tag:
        errors.append("sponsor_enabled requires ad_tag")
    if not valid_hostname(tls_domain) or "." not in tls_domain:
        errors.append("tls_domain must be a valid domain name containing a dot")
    if web_enabled:
        if not valid_hostname(web_fqdn) or "." not in web_fqdn:
            errors.append("web_enabled requires web_fqdn to be a valid fully qualified domain")

    # Extra SNI domains (tls_domains): same hostname rule as the
    # primary; the primary itself and duplicates are dropped, and the
    # list is capped so a paste error cannot grow the config without
    # bound.
    raw_domains = data.get("tls_domains", [])
    if isinstance(raw_domains, str):
        raw_domains = raw_domains.split(",")
    if not isinstance(raw_domains, (list, tuple)):
        errors.append("tls_domains must be a list of domain names")
        raw_domains = []
    tls_domains = []
    for item in raw_domains:
        item = str(item or "").strip()
        if not item:
            continue
        if not valid_hostname(item) or "." not in item:
            errors.append("tls_domains entry %r is not a valid domain name" % item)
        elif item != tls_domain and item not in tls_domains:
            tls_domains.append(item)
    if len(tls_domains) > 8:
        errors.append("tls_domains is limited to 8 extra domains")
        tls_domains = tls_domains[:8]

    support_handle = normalize_support_handle(data.get("support_handle", ""))
    if support_handle is None:
        errors.append("support_handle must be a Telegram username (@name) or t.me link")
        support_handle = ""

    settings = {
        "sponsor_enabled": sponsor_enabled,
        "ad_tag": ad_tag,
        "tls_domain": tls_domain,
        "tls_domains": tls_domains,
        "web_enabled": web_enabled,
        "web_fqdn": web_fqdn,
        "unknown_sni_mask": unknown_sni_mask,
        "support_handle": support_handle,
        "promotion_done": bool(data.get("promotion_done", False)),
        "sponsor_tested": bool(data.get("sponsor_tested", False)),
    }
    return settings, errors


def persist_settings(settings):
    """Atomically write the pending settings file (mode 0600).
    entrypoint.sh consumes it at the next container start."""
    pending_path, _ = settings_paths()
    tmp_path = pending_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(settings, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, pending_path)


def public_endpoint():
    host = (os.environ.get("RAILWAY_TCP_PROXY_DOMAIN", "")
            or os.environ.get("PUBLIC_HOST", ""))
    port = (os.environ.get("RAILWAY_TCP_PROXY_PORT", "")
            or os.environ.get("PUBLIC_PORT", ""))
    return host, port


def _ee_link(host, port, secret, domain):
    return ("tg://proxy?server=%s&port=%s&secret=ee%s%s"
            % (host, port, secret, domain.encode("ascii").hex()))


def _dd_link(host, port, secret):
    return "tg://proxy?server=%s&port=%s&secret=dd%s" % (host, port, secret)


def build_links(eff):
    host, port = public_endpoint()
    links = {"configured": bool(USER_SECRET and host and port),
             "support_handle": eff["support_handle"]}
    if USER_SECRET:
        links["ee"] = (_ee_link(host, port, USER_SECRET, eff["tls_domain"])
                       if host and port else None)
        links["dd"] = (_dd_link(host, port, USER_SECRET)
                       if host and port else None)
        links["web"] = ("tg://webproxy?server=%s&secret=dd%s"
                        % (eff["web_fqdn"], USER_SECRET)) if eff["web_fqdn"] else None
        # One ee link per served SNI domain (primary first, marked);
        # Telemt serves all of them simultaneously via tls_domains.
        domains = [eff["tls_domain"]] + list(eff["tls_domains"])
        links["ee_links"] = [
            {"domain": domain,
             "primary": domain == eff["tls_domain"],
             "link": (_ee_link(host, port, USER_SECRET, domain)
                      if host and port else None)}
            for domain in domains
        ]
        # Per-group links for EXTRA_SECRETS users (ee uses the primary
        # SNI domain, like the core user's link).
        links["extras"] = [
            {"name": user["name"],
             "ee": (_ee_link(host, port, user["secret"], eff["tls_domain"])
                    if host and port else None),
             "dd": (_dd_link(host, port, user["secret"])
                    if host and port else None)}
            for user in EXTRA_USERS
        ]
    else:
        links.update({"ee": None, "dd": None, "web": None,
                      "ee_links": [], "extras": []})
    return links


def engine_up():
    try:
        with socket.create_connection(("127.0.0.1", MTPROXY_PORT), timeout=1.5):
            return True
    except OSError:
        return False


def _dns_resolves(hostname):
    try:
        socket.getaddrinfo(hostname, None)
        return True
    except OSError:
        return False


def _http_ok(host, port, path):
    try:
        conn = http.client.HTTPConnection(host, port, timeout=2)
        conn.request("GET", path)
        resp = conn.getresponse()
        resp.read()
        conn.close()
        return resp.status == 200
    except OSError:
        return False


# --- Telemt Control API (loopback) -------------------------------------------
# Verified against Telemt 3.5.17's API reference
# (docs/Architecture/API/API.md): responses use a success envelope
# {"ok": true, "data": ...}; GET /v1/stats/summary returns
# uptime_seconds / connections_total / connections_bad_total /
# configured_users; GET /v1/stats/users returns per-user rows with
# username / current_connections / total_octets / active_unique_ips;
# POST /v1/system/reload answers 202. Schemas vary across versions, so
# every field is treated as optional and parsing never raises.

def _telemt_api_request(method, path, timeout=TELEMT_API_TIMEOUT):
    """One Control API call; returns the unwrapped `data` member (or {}
    for an accepted empty-body response), None on any failure."""
    headers = {}
    if TELEMT_API_TOKEN:
        headers["Authorization"] = "Bearer " + TELEMT_API_TOKEN
    try:
        conn = http.client.HTTPConnection("127.0.0.1", TELEMT_API_PORT,
                                          timeout=timeout)
        conn.request(method, path, headers=headers)
        resp = conn.getresponse()
        status = resp.status
        raw = resp.read()
        conn.close()
    except OSError:
        return None
    if status not in (200, 201, 202):
        return None
    if not raw:
        return {}
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if isinstance(payload, dict):
        if payload.get("ok") is False:
            return None
        data = payload.get("data")
        return data if data is not None else payload
    return payload


def telemt_api_reload():
    """Ask Telemt to hot-reload its config. True only when the API
    accepted the request; the caller keeps the restart fallback."""
    return _telemt_api_request("POST", "/v1/system/reload") is not None


def telemt_api_health():
    """True when the Control API answers /v1/health. This is the
    canary/deep-health signal: it proves the engine's event loop is
    alive, which a bare TCP accept cannot."""
    return _telemt_api_request("GET", "/v1/health") is not None


def _telemt_api_call(method, path, body=None):
    """One Control API call with an optional JSON body (v5).

    Returns (status, data): data is the unwrapped `data` member of the
    success envelope (or the decoded payload when there is no
    envelope). Returns (status, None) for an error envelope / HTTP
    error with a readable status, and (None, None) on transport
    failure. Unlike _telemt_api_request this preserves the status, so
    user-management callers can tell 404 (no such user) from 201
    (created) and from a dead engine."""
    headers = {}
    if TELEMT_API_TOKEN:
        headers["Authorization"] = "Bearer " + TELEMT_API_TOKEN
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        conn = http.client.HTTPConnection("127.0.0.1", TELEMT_API_PORT,
                                          timeout=TELEMT_API_TIMEOUT)
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        status = resp.status
        raw = resp.read()
        conn.close()
    except OSError:
        return None, None
    if not raw:
        return status, {}
    try:
        decoded = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return status, None
    if isinstance(decoded, dict):
        if decoded.get("ok") is False:
            return status, None
        data = decoded.get("data")
        return status, data if data is not None else decoded
    return status, decoded


# --- panel-managed users (v5) -------------------------------------------------
# Telemt 3.5.17's Control API natively supports per-user quotas,
# expiry, connection/IP limits and rate limits (docs/Architecture/
# API/API.md at tag 3.5.17: POST/PATCH/DELETE /v1/users, rotate-secret,
# reset-quota, GET /v1/stats/users/quota). This corrects the round-6
# A2 deferral, whose premise (rotate-secret documented as 404) does
# not hold for 3.5.17: the endpoint exists and returns the new secret.
#
# The panel owns the durable record in panel-users.json on the data
# dir: the API applies changes live, and entrypoint.sh re-emits the
# file into telemt.toml at every boot (the config is regenerated from
# scratch, so API-only users would otherwise vanish on restart).
# Mutations therefore go API-first, then file; when the API is down
# the file is still written and the response says restart_required —
# the same contract as panel settings.

USERS_FILE_NAME = "panel-users.json"
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_EXPIRY_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")
_QUOTA_PERIODS = ("daily", "weekly", "monthly")
_RATE_LIMIT_MAX = 100000000000


def users_path():
    override = os.environ.get("PANEL_USERS_FILE", "")
    if override:
        return override
    return os.path.join(data_dir(), USERS_FILE_NAME)


def load_panel_users():
    """The panel-managed user store: {username: entry}. Any read or
    parse problem yields {} — the panel must never die over its own
    store; entrypoint.sh independently quarantines a corrupt file."""
    try:
        with open(users_path(), "r", encoding="utf-8") as fh:
            root = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(root, dict) or not isinstance(root.get("users"), dict):
        return {}
    return {name: entry for name, entry in root["users"].items()
            if isinstance(entry, dict)}


def persist_panel_users(users):
    """Atomically write the user store (mode 0600), mirroring
    persist_settings. Raises OSError on failure."""
    path = users_path()
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump({"version": 1, "users": users}, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, path)


def _user_pos_int(data, field, errors, required_positive=True):
    """Read an optional positive-int user field. Returns the value or
    None (absent/cleared); appends to errors on a bad value."""
    value = data.get(field)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        errors.append("%s must be an integer" % field)
        return None
    if required_positive and value <= 0:
        errors.append("%s must be positive" % field)
        return None
    return value


def validate_user_fields(data, for_create):
    """Normalize + validate the per-user limit fields shared by the
    create/update endpoints and backup restore. Returns (fields,
    errors); fields uses Telemt API names and contains only the keys
    the caller provided (PATCH semantics), with explicit None meaning
    "clear". On create, absent limit fields stay absent."""
    errors = []
    fields = {}

    secret = data.get("secret")
    if secret is not None:
        if not isinstance(secret, str) or not is_hex32(secret):
            errors.append("secret must be exactly 32 hex characters")
        else:
            fields["secret"] = secret.lower()
    elif for_create:
        fields["secret"] = secrets.token_hex(16)

    quota = _user_pos_int(data, "data_quota_bytes", errors)
    if "data_quota_bytes" in data:
        fields["data_quota_bytes"] = quota
    period = data.get("quota_period")
    if "quota_period" in data:
        if period is not None and period not in _QUOTA_PERIODS:
            errors.append("quota_period must be daily, weekly or monthly")
            period = None
        fields["quota_period"] = period
    effective_quota = fields.get("data_quota_bytes", data.get("_current_quota"))
    if fields.get("quota_period") is not None and not effective_quota:
        errors.append("quota_period requires a positive data_quota_bytes")

    expiry = data.get("expiration_rfc3339")
    if "expiration_rfc3339" in data:
        if expiry is not None and (not isinstance(expiry, str)
                                   or not _EXPIRY_RE.match(expiry)):
            errors.append("expiration_rfc3339 must be an RFC3339 timestamp")
            expiry = None
        fields["expiration_rfc3339"] = expiry

    for field in ("max_tcp_conns", "max_unique_ips"):
        value = _user_pos_int(data, field, errors)
        if field in data:
            fields[field] = value

    rates = {}
    for field in ("rate_limit_up_bps", "rate_limit_down_bps"):
        value = data.get(field)
        if field in data:
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, int) \
                        or value < 0 or value > _RATE_LIMIT_MAX:
                    errors.append(
                        "%s must be an integer in 0..%d" % (field, _RATE_LIMIT_MAX))
                    value = None
            rates[field] = value
            fields[field] = value
    if rates:
        ups = rates.get("rate_limit_up_bps") or 0
        downs = rates.get("rate_limit_down_bps") or 0
        if "rate_limit_up_bps" in fields and "rate_limit_down_bps" in fields \
                and fields["rate_limit_up_bps"] is not None \
                and fields["rate_limit_down_bps"] is not None \
                and ups == 0 and downs == 0:
            errors.append("rate limits need at least one non-zero direction")

    ad_tag = data.get("user_ad_tag")
    if "user_ad_tag" in data:
        if ad_tag is not None and (not isinstance(ad_tag, str)
                                   or not is_hex32(ad_tag)):
            errors.append("user_ad_tag must be exactly 32 hex characters")
            ad_tag = None
        fields["user_ad_tag"] = ad_tag.lower() if isinstance(ad_tag, str) else None

    if "enabled" in data:
        if not isinstance(data.get("enabled"), bool):
            errors.append("enabled must be a boolean")
        else:
            fields["enabled"] = data["enabled"]
    return fields, errors


def validate_new_username(name, store):
    """Create-time username rules: Telemt's alphabet, the reserved
    core name, no collision with env EXTRA_SECRETS users (entrypoint
    would refuse the merged config) and no duplicate in the store."""
    if not isinstance(name, str) or not _USERNAME_RE.match(name or ""):
        return "username must match [A-Za-z0-9_.-]{1,64}"
    if name == "user":
        return "username 'user' is reserved for the core secret"
    if any(u["name"] == name for u in EXTRA_USERS):
        return "username collides with an EXTRA_SECRETS user"
    if name in store:
        return "username already exists"
    return None


def user_store_entry(fields, existing=None):
    """Merge validated API fields into a store entry (None clears a
    limit). page_token is preserved/generated here, never via the API
    payload."""
    entry = dict(existing or {})
    for key, value in fields.items():
        if value is None:
            entry.pop(key, None)
        else:
            entry[key] = value
    # Telemt rejects a rate-limit pair with both directions at 0, and
    # entrypoint.sh's emitter would quarantine the whole store over
    # it — normalize a merged all-zero/absent pair away instead.
    if not entry.get("rate_limit_up_bps") and not entry.get("rate_limit_down_bps"):
        entry.pop("rate_limit_up_bps", None)
        entry.pop("rate_limit_down_bps", None)
    if not entry.get("page_token"):
        entry["page_token"] = secrets.token_urlsafe(24)
    return entry


def find_user_by_token(token):
    """Resolve a per-user page token to (username, entry) or
    (None, None). Constant-time comparison per entry; the token is
    the only credential the public page has, so it is long (192 bits)
    and unguessable."""
    if not token:
        return None, None
    for name, entry in load_panel_users().items():
        stored = entry.get("page_token")
        if stored and hmac.compare_digest(stored, token):
            return name, entry
    return None, None


def telemt_users():
    """GET /v1/users rows keyed by username, or None when the API is
    unreachable. Rows are Telemt's UserInfo: limits, live counters and
    derived links (the API never returns the secret itself)."""
    status, data = _telemt_api_call("GET", "/v1/users")
    if status != 200 or not isinstance(data, list):
        return None
    out = {}
    for row in data:
        if isinstance(row, dict) and row.get("username"):
            out[row["username"]] = row
    return out


def telemt_quota_used():
    """{username: used_bytes} from GET /v1/stats/users/quota (only
    users with a positive quota appear), or {} when unavailable."""
    status, data = _telemt_api_call("GET", "/v1/stats/users/quota")
    if status != 200 or not isinstance(data, dict):
        return {}
    out = {}
    for row in data.get("users") or []:
        if isinstance(row, dict) and row.get("username") \
                and isinstance(row.get("used_bytes"), (int, float)):
            out[row["username"]] = row["used_bytes"]
    return out


def user_links_local(name, entry, eff):
    """ee/dd links computed locally from a store entry's secret (the
    fallback when the Control API is down; the API's own derived
    links are preferred when available)."""
    host, port = public_endpoint()
    secret = entry.get("secret")
    if not secret or not host or not port:
        return {"ee": [], "dd": []}
    domains = [eff["tls_domain"]] + list(eff["tls_domains"])
    return {
        "ee": [{"domain": d, "link": _ee_link(host, port, secret, d)}
               for d in domains],
        "dd": [_dd_link(host, port, secret)],
    }


def user_links_from_api(row):
    """Normalize a UserInfo.links object ({tls: [...], secure: [...],
    tls_domains: [{domain, link}]}) into the panel's {ee, dd} shape."""
    links = row.get("links") or {}
    ee = []
    for link in links.get("tls") or []:
        if isinstance(link, str):
            ee.append({"domain": None, "link": link})
    for item in links.get("tls_domains") or []:
        if isinstance(item, dict) and item.get("link"):
            ee.append({"domain": item.get("domain"), "link": item["link"]})
    dd = [link for link in (links.get("secure") or [])
          if isinstance(link, str)]
    return {"ee": ee, "dd": dd}


# --- traffic history (S5) ----------------------------------------------------

def history_path():
    return os.path.join(data_dir(), HISTORY_FILE_NAME)


def history_append(point):
    """Append one snapshot to the JSONL ring, trimming to the cap.
    Best-effort: history must never take the panel down."""
    try:
        path = history_path()
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(point, sort_keys=True) + "\n")
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.readlines()
        if len(lines) > HISTORY_MAX_POINTS:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.writelines(lines[-HISTORY_MAX_POINTS:])
            os.replace(tmp, path)
    except OSError:
        pass


def history_read():
    points = []
    try:
        with open(history_path(), "r", encoding="utf-8") as fh:
            for line in fh:
                try:
                    point = json.loads(line)
                except ValueError:
                    continue
                if isinstance(point, dict) and "ts" in point:
                    points.append(point)
    except OSError:
        pass
    return points[-HISTORY_MAX_POINTS:]


def _history_loop():
    while True:
        time.sleep(HISTORY_INTERVAL)
        _sweep_state()  # session/fail prune rides this always-on loop too
        stats = telemt_stats()
        if stats is None:
            continue  # API down: leave a gap, never a fabricated point
        history_append({
            "ts": int(time.time()),
            "total_octets": stats.get("total_octets"),
            "connections_total": stats.get("connections_total"),
            "active_connections": stats.get("active_connections"),
        })


# --- canary (S2) ---------------------------------------------------------------

def _canary_loop():
    """Panel-as-canary: when the Control API stays dead past the grace
    period, exit non-zero so entrypoint.sh tears the service down and
    the platform restarts it. The decision is logged first — the
    Railway log must say WHY the service restarted.

    The clock is anchored to the first successful engine contact
    (B4), not to panel start: the entrypoint starts this panel BEFORE
    downloading Telemt, and that download is unbounded, so counting
    from panel start would kill healthy slow boots. Only when the
    engine has never answered at all within CANARY_BOOT_TIMEOUT is
    the boot itself treated as wedged and strikes counted."""
    fails = 0
    engine_seen_at = None
    while True:
        time.sleep(CANARY_INTERVAL)
        if telemt_api_health():
            if engine_seen_at is None:
                engine_seen_at = time.time()
            fails = 0
            continue
        now = time.time()
        if engine_seen_at is None:
            if now - STARTED_AT < CANARY_BOOT_TIMEOUT:
                continue  # engine may still be downloading/starting
        elif now - engine_seen_at < CANARY_GRACE:
            continue  # grace after first contact (engine restarts)
        fails += 1
        sys.stderr.write(
            "[panel] canary: Telemt Control API /v1/health failed "
            "(%d/%d)\n" % (fails, CANARY_STRIKES))
        sys.stderr.flush()
        if fails >= CANARY_STRIKES:
            sys.stderr.write(
                "[panel] canary: engine API dead after grace period; "
                "exiting non-zero so the service is restarted\n")
            sys.stderr.flush()
            os._exit(3)


def telemt_stats():
    """Real engine numbers from the Control API, or None when the API
    is unreachable (the caller then falls back to the TCP probe)."""
    summary = _telemt_api_request("GET", "/v1/stats/summary")
    if not isinstance(summary, dict):
        return None
    stats = {
        "uptime_seconds": summary.get("uptime_seconds"),
        "connections_total": summary.get("connections_total"),
        "connections_bad_total": summary.get("connections_bad_total"),
        "configured_users": summary.get("configured_users"),
        "active_connections": None,
        "total_octets": None,
        "users": None,
    }
    users = _telemt_api_request("GET", "/v1/stats/users")
    if isinstance(users, list):
        rows = []
        total_octets = 0
        active = 0
        seen_octets = False
        seen_active = False
        for row in users:
            if not isinstance(row, dict) or not row.get("username"):
                continue
            entry = {"username": row["username"]}
            for key in ("current_connections", "total_octets",
                        "active_unique_ips"):
                if isinstance(row.get(key), (int, float)):
                    entry[key] = row[key]
            rows.append(entry)
            if "total_octets" in entry:
                total_octets += entry["total_octets"]
                seen_octets = True
            if "current_connections" in entry:
                active += entry["current_connections"]
                seen_active = True
        stats["users"] = rows
        if seen_octets:
            stats["total_octets"] = total_octets
        if seen_active:
            stats["active_connections"] = active
    return stats


def fetch_latest_telemt_version(url=None):
    """Latest Telemt release tag from the GitHub API, or None on any
    failure (offline, rate-limited, malformed). Manual checks only."""
    try:
        req = urllib.request.Request(
            url or LATEST_RELEASE_URL,
            headers={"Accept": "application/vnd.github+json",
                     "User-Agent": "MeowStable-panel"})
        with urllib.request.urlopen(req, timeout=4) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    tag = payload.get("tag_name") if isinstance(payload, dict) else None
    if not isinstance(tag, str) or not tag:
        return None
    return tag[1:] if tag.startswith("v") else tag


def _version_tuple(value):
    try:
        return tuple(int(part) for part in str(value).split("."))
    except ValueError:
        return None


# --- panel 2FA / TOTP (v5) ---------------------------------------------------
# Optional RFC 6238 TOTP second factor for the panel login, stdlib
# only. Lessons carried from 3x-ui's TOTP implementation (audited for
# this kit): strict base32 validation (an empty or malformed secret
# once silently disabled 2FA there), replay protection via the last
# accepted counter, and changing the secret requires disabling with
# password + a current code first. State lives in panel-totp.json on
# the data dir (mode 0600). Default is OFF: the login flow is
# unchanged until the operator enables it in Settings. Recovery codes
# are shown exactly once at enable time; only SHA-256 hashes persist.

TOTP_FILE_NAME = "panel-totp.json"
TOTP_PERIOD = 30
TOTP_DIGITS = 6
_B32_RE = re.compile(r"^[A-Z2-7]+=*$")


def totp_path():
    return os.path.join(data_dir(), TOTP_FILE_NAME)


def totp_load():
    try:
        with open(totp_path(), "r", encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def totp_save(state):
    path = totp_path()
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, path)


def totp_enabled():
    state = totp_load()
    return bool(state.get("enabled") and state.get("secret"))


def _b32_decode(secret):
    """Decode a base32 TOTP secret, or None when it is not valid
    base32 (the strictness is the point — see the section header)."""
    if not isinstance(secret, str):
        return None
    normalized = secret.strip().replace(" ", "").upper()
    if not normalized or not _B32_RE.match(normalized):
        return None
    padded = normalized + "=" * (-len(normalized) % 8)
    try:
        raw = base64.b32decode(padded)
    except (ValueError, binascii.Error):
        return None
    return raw or None


def _totp_at(raw_secret, counter):
    msg = struct.pack(">Q", counter)
    digest = hmac.new(raw_secret, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) \
        % (10 ** TOTP_DIGITS)
    return "%0*d" % (TOTP_DIGITS, code)


def totp_code(secret, at=None):
    """The current TOTP code for a base32 secret (setup preview)."""
    raw = _b32_decode(secret)
    if raw is None:
        return None
    counter = int((at if at is not None else time.time()) // TOTP_PERIOD)
    return _totp_at(raw, counter)


def totp_verify(secret, code, state=None, at=None):
    """Verify a code with a ±1 step window and replay protection: a
    counter that was already accepted (or an older one) never
    verifies twice. On success the accepted counter is recorded into
    `state` (the caller persists it). Returns True/False."""
    raw = _b32_decode(secret)
    if raw is None or not isinstance(code, str):
        return False
    code = code.strip()
    if not re.fullmatch(r"\d{%d}" % TOTP_DIGITS, code):
        return False
    now = int((at if at is not None else time.time()) // TOTP_PERIOD)
    last = -1
    if isinstance(state, dict):
        try:
            last = int(state.get("last_counter", -1))
        except (TypeError, ValueError):
            last = -1
    for counter in (now - 1, now, now + 1):
        if counter <= last or counter < 0:
            continue
        if hmac.compare_digest(_totp_at(raw, counter), code):
            if isinstance(state, dict):
                state["last_counter"] = counter
            return True
    return False


def _recovery_code_hash(code):
    normalized = re.sub(r"[^0-9a-z]", "", code.lower())
    return hashlib.sha256(normalized.encode("ascii")).hexdigest()


def totp_use_recovery_code(state, code):
    """Consume a one-time recovery code: True when it matched a stored
    hash (the hash is removed — single use)."""
    if not isinstance(code, str):
        return False
    digest = _recovery_code_hash(code)
    hashes = state.get("recovery_hashes") or []
    for i, stored in enumerate(hashes):
        if isinstance(stored, str) and hmac.compare_digest(stored, digest):
            del hashes[i]
            state["recovery_hashes"] = hashes
            return True
    return False


def totp_new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def totp_otpauth_uri(secret, account):
    label = urllib.parse.quote("MeowStable:%s" % account, safe="")
    return ("otpauth://totp/%s?secret=%s&issuer=MeowStable&digits=%d&period=%d"
            % (label, secret, TOTP_DIGITS, TOTP_PERIOD))


# --- encrypted backup / restore (v5) ------------------------------------------
# POST /panel/api/backup/export produces a passphrase-encrypted JSON
# envelope; import reverses it. The scheme is documented honestly —
# it is a stdlib construction, NOT a vetted AEAD:
#   key        = PBKDF2-HMAC-SHA256(passphrase, salt, 200k rounds, 32B)
#   keystream  = HMAC-SHA256(key, nonce || counter_u64be) blocks, XORed
#   tag        = HMAC-SHA256(key, "meowstable-backup-v1" || nonce || ct)
# The tag is verified (constant-time) BEFORE decryption, so a wrong
# passphrase or any tampering fails closed. The plaintext carries the
# panel settings, the panel-managed users (secrets and page tokens
# included) and the core USER_SECRET — everything a panic rebuild
# needs; that is exactly why the envelope is encrypted and why the UI
# enforces a >= 10 character passphrase.

BACKUP_APP = "meowstable-backup"
BACKUP_KDF_ROUNDS = 200000


def _backup_key(passphrase, salt, rounds):
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"),
                               salt, rounds, dklen=32)


def _backup_keystream(key, nonce, length):
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hmac.new(key, nonce + struct.pack(">Q", counter),
                            hashlib.sha256).digest())
        counter += 1
    return bytes(out[:length])


def backup_encrypt(plaintext, passphrase):
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(16)
    key = _backup_key(passphrase, salt, BACKUP_KDF_ROUNDS)
    stream = _backup_keystream(key, nonce, len(plaintext))
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(key, b"meowstable-backup-v1" + nonce + ciphertext,
                   hashlib.sha256).hexdigest()
    return {
        "app": BACKUP_APP,
        "version": 1,
        "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "kdf": {"name": "PBKDF2-HMAC-SHA256", "rounds": BACKUP_KDF_ROUNDS,
                "salt": base64.b64encode(salt).decode("ascii")},
        "cipher": {"name": "HMAC-SHA256-CTR-XOR (stdlib construction)",
                   "nonce": base64.b64encode(nonce).decode("ascii"),
                   "tag": tag,
                   "data": base64.b64encode(ciphertext).decode("ascii")},
    }


def backup_decrypt(envelope, passphrase):
    """Plaintext bytes, or None for a malformed envelope, a wrong
    passphrase or a tampered ciphertext (all fail closed)."""
    if not isinstance(envelope, dict) or envelope.get("app") != BACKUP_APP:
        return None
    try:
        kdf = envelope["kdf"]
        cipher = envelope["cipher"]
        salt = base64.b64decode(kdf["salt"])
        rounds = int(kdf["rounds"])
        nonce = base64.b64decode(cipher["nonce"])
        ciphertext = base64.b64decode(cipher["data"])
        tag = cipher["tag"]
    except (KeyError, TypeError, ValueError):
        return None
    if rounds <= 0 or rounds > 5000000 or not isinstance(tag, str):
        return None
    key = _backup_key(passphrase, salt, rounds)
    expected = hmac.new(key, b"meowstable-backup-v1" + nonce + ciphertext,
                        hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, tag):
        return None
    stream = _backup_keystream(key, nonce, len(ciphertext))
    return bytes(a ^ b for a, b in zip(ciphertext, stream))


# --- sessions --------------------------------------------------------------
_sessions = {}            # token -> expiry epoch
_login_fails = {}         # ip -> [epoch, ...]
_preauth = {}             # v5: pre-TOTP token -> expiry epoch
_state_lock = threading.Lock()


def session_valid(token):
    if not token:
        return False
    with _state_lock:
        expiry = _sessions.get(token)
        if expiry is None:
            return False
        if expiry < time.time():
            _sessions.pop(token, None)
            return False
        return True


def login_rate_limited(ip):
    now = time.time()
    with _state_lock:
        recent = [t for t in _login_fails.get(ip, []) if now - t < LOGIN_WINDOW]
        _login_fails[ip] = recent
        return len(recent) >= LOGIN_MAX_FAILS


def login_failed(ip):
    with _state_lock:
        _login_fails.setdefault(ip, []).append(time.time())


def _sweep_state():
    """Prune expired sessions and stale login-fail timestamps.
    Without this, both dicts only ever shrink when the same token/IP
    is seen again, so a long-lived panel accumulates them unboundedly
    (audit missing-feature #4). Called from the always-on history
    loop; cheap and lock-guarded."""
    now = time.time()
    with _state_lock:
        for token in [t for t, exp in _sessions.items() if exp <= now]:
            _sessions.pop(token, None)
        for ip in list(_login_fails):
            recent = [t for t in _login_fails[ip] if now - t < LOGIN_WINDOW]
            if recent:
                _login_fails[ip] = recent
            else:
                _login_fails.pop(ip, None)
        for token in [t for t, exp in _preauth.items() if exp <= now]:
            _preauth.pop(token, None)


def load_ui():
    try:
        with open(PANEL_UI_FILE, "rb") as fh:
            return fh.read()
    except OSError:
        return None


PANEL_UI_HTML = load_ui()


def _extract_qr_js():
    """Slice the embedded qrcode-generator library out of the panel
    UI so the public per-user page can draw QR codes with the exact
    same audited code — no second copy to maintain, no CDN. Returns
    "" when the markers are not found (the page then skips QR)."""
    if not PANEL_UI_HTML:
        return ""
    try:
        text = PANEL_UI_HTML.decode("utf-8")
    except UnicodeDecodeError:
        return ""
    start_marker = "var qrcode=function(){"
    end_marker = "((function(){return qrcode}));"
    start = text.find(start_marker)
    end = text.find(end_marker)
    if start < 0 or end < 0 or end <= start:
        return ""
    return text[start:end + len(end_marker)]


USER_PAGE_QR_JS = _extract_qr_js()

USER_PAGE_404_HTML = """<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>یافت نشد</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;
background:#020409;color:#f2f6ff;font-family:Tahoma,Vazirmatn,sans-serif}
.card{background:rgba(13,20,38,.85);border:1px solid rgba(148,184,255,.14);
border-radius:16px;padding:28px;max-width:420px;text-align:center}
p{color:#a9b8d8;line-height:1.9}</style></head>
<body><div class="card"><h1>این لینک معتبر نیست</h1>
<p>لینک کاربر پیدا نشد یا عوض شده است. از مدیر سرویس لینک تازه بگیرید.</p>
</div></body></html>"""


def _fmt_bytes(n):
    if n is None:
        return "—"
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return ("%.0f %s" if n == int(n) else "%.1f %s") % (n, unit)
        n /= 1024.0
    return "—"


def render_user_page(view, support_handle):
    """The public per-user page (v5): link + QR + quota remaining +
    expiry for exactly one user. Served only via the unguessable
    page token; contains NO admin data — no other users, no settings,
    no core secret. All dynamic values are HTML-escaped."""
    import html as _html

    def esc(value):
        return _html.escape(str(value), quote=True)

    name = esc(view["username"])
    ee = view["links"]["ee"][0]["link"] if view["links"]["ee"] else ""
    dd = view["links"]["dd"][0] if view["links"]["dd"] else ""
    quota = view.get("data_quota_bytes")
    used = view.get("used_bytes")
    remaining = view.get("quota_remaining_bytes")
    if quota:
        pct = 0
        if used is not None:
            pct = max(0, min(100, round(100 * used / quota)))
        quota_html = (
            '<div class="quota"><div class="qrow"><span>حجم کل</span><b>%s</b></div>'
            '<div class="qrow"><span>مصرف‌شده</span><b>%s</b></div>'
            '<div class="qrow"><span>باقی‌مانده</span><b>%s</b></div>'
            '<div class="bar"><i style="width:%d%%"></i></div></div>'
            % (esc(_fmt_bytes(quota)), esc(_fmt_bytes(used)),
               esc(_fmt_bytes(remaining)), pct))
    else:
        quota_html = '<p class="muted">برای این کاربر سقف حجم تعیین نشده است.</p>'
    expiry = view.get("expiration_rfc3339")
    expiry_html = ('<div class="qrow"><span>انقضا</span><b dir="ltr">%s</b></div>'
                   % esc(expiry[:10])) if expiry else ""
    if not view.get("enabled", True):
        state_html = '<p class="warn">این کاربر در حال حاضر غیرفعال است.</p>'
    else:
        state_html = ""
    support_html = ""
    if support_handle:
        handle = support_handle if support_handle.startswith("@") \
            else "@" + support_handle
        support_html = ('<p class="muted">پشتیبانی: <a href="https://t.me/%s">%s</a></p>'
                        % (esc(handle.lstrip("@")), esc(handle)))
    qr_script = ""
    if USER_PAGE_QR_JS and ee:
        qr_script = ("<script>" + USER_PAGE_QR_JS + "</script>"
                     "<script>(function(){try{var q=qrcode(0,'M');"
                     "q.addData(" + json.dumps(ee).replace("</", "<\\/") + ");q.make();"
                     "document.getElementById('qr').innerHTML=q.createSvgTag({cellSize:4,margin:8,scalable:true});"
                     "}catch(e){}})();</script>")
    return """<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>لینک اتصال — %(name)s</title>
<style>
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;padding:18px;
background:radial-gradient(60rem 30rem at 85%% -10%%,rgba(45,212,191,.14),transparent 60%%),
radial-gradient(50rem 26rem at -10%% 110%%,rgba(56,132,255,.16),transparent 60%%),#020409;
color:#f2f6ff;font-family:Tahoma,Vazirmatn,system-ui,sans-serif}
.card{background:rgba(13,20,38,.85);border:1px solid rgba(148,184,255,.14);
border-radius:18px;padding:26px;max-width:460px;width:100%%}
h1{font-size:20px;margin:0 0 4px}.muted{color:#a9b8d8;line-height:1.9}
.warn{color:#fda4af}.linkbox{background:rgba(2,4,9,.55);border:1px solid rgba(148,184,255,.14);
border-radius:12px;padding:10px;word-break:break-all;font-size:12px;direction:ltr;text-align:left}
button{background:#2dd4bf;color:#04211c;border:0;border-radius:10px;padding:10px 16px;
font-weight:700;cursor:pointer;margin-top:10px;min-height:44px}
button.ghost{background:rgba(13,20,38,.6);color:#f2f6ff;border:1px solid rgba(148,184,255,.25)}
.qrow{display:flex;justify-content:space-between;padding:4px 0;color:#a9b8d8}
.qrow b{color:#f2f6ff}.bar{height:10px;border-radius:99px;background:rgba(148,184,255,.15);overflow:hidden;margin-top:8px}
.bar i{display:block;height:100%%;background:#2dd4bf}
#qr{background:#fff;border-radius:12px;padding:6px;margin:14px auto;width:fit-content}
#qr svg{display:block}a{color:#2dd4bf}
</style></head>
<body><div class="card">
<h1>لینک اتصال شما</h1>
<p class="muted">کاربر: <b style="color:#f2f6ff">%(name)s</b></p>
%(state)s%(quota)s%(expiry)s
<p class="muted">لینک امن (FakeTLS / ee) — روی دکمه بزنید تا در تلگرام باز شود، یا کپی کنید:</p>
<div class="linkbox" id="ee">%(ee)s</div>
<button onclick="location.href=document.getElementById('ee').textContent.trim()">باز کردن در تلگرام</button>
<button class="ghost" onclick="navigator.clipboard&&navigator.clipboard.writeText(document.getElementById('ee').textContent.trim())">کپی لینک ee</button>
<div id="qr"></div>
<p class="muted">لینک dd (بدون FakeTLS):</p>
<div class="linkbox" id="dd">%(dd)s</div>
<button class="ghost" onclick="navigator.clipboard&&navigator.clipboard.writeText(document.getElementById('dd').textContent.trim())">کپی لینک dd</button>
%(support)s
</div>%(qr)s</body></html>""" % {
        "name": name, "state": state_html, "quota": quota_html,
        "expiry": expiry_html, "ee": esc(ee), "dd": esc(dd),
        "support": support_html, "qr": qr_script,
    }


def load_decoy():
    try:
        with open(os.path.join(DECOY_DIR, "index.html"), "rb") as fh:
            return fh.read()
    except OSError:
        return b"<!doctype html><title>Notes</title><p>Under construction.</p>"


DECOY_HTML = load_decoy()


class DecoyHandler(BaseHTTPRequestHandler):
    """Loopback-only decoy origin for Telemt's WEB decoy."""

    def _serve(self):
        body = DECOY_HTML
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = _serve
    do_HEAD = _serve
    do_POST = _serve
    do_PUT = _serve
    do_DELETE = _serve

    def log_message(self, *args):
        pass


class BodyError(Exception):
    """The request body cannot be accepted; carries the HTTP status."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class PanelHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # Never log the query string: WEB capabilities (bridge tokens,
        # session ids) travel in it.
        path = (self.path or "").split("?", 1)[0]
        sys.stderr.write("[panel] %s %s\n" % (self.command, path))

    # -- low-level senders --------------------------------------------------
    def _send(self, status, body, content_type="text/plain; charset=utf-8",
              extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        # Panel/API responses only (the WEB relay does not come
        # through here): never let a browser MIME-sniff a response
        # into something executable (audit missing-feature #2).
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra_headers or []):
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, status, obj, extra_headers=None):
        body = json.dumps(obj).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", extra_headers)

    # -- request body --------------------------------------------------------
    def _read_chunked(self):
        chunks = []
        total = 0
        while True:
            line = self.rfile.readline(65536)
            if not line:
                raise BodyError(400, b"Bad Request: truncated chunked body")
            try:
                size = int(line.split(b";", 1)[0].strip(), 16)
            except ValueError:
                raise BodyError(400, b"Bad Request: invalid chunk size")
            if size == 0:
                # Consume any trailer headers up to the blank line.
                while True:
                    trailer = self.rfile.readline(65536)
                    if trailer in (b"\r\n", b"\n", b""):
                        break
                break
            total += size
            if total > MAX_BODY_BYTES:
                raise BodyError(413, b"Request body too large")
            data = self.rfile.read(size)
            self.rfile.read(2)  # trailing CRLF after the chunk
            chunks.append(data)
        return b"".join(chunks)

    def _request_body(self):
        transfer_encoding = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in transfer_encoding:
            return self._read_chunked()
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return None
        try:
            length = int(raw_length)
        except ValueError:
            raise BodyError(400, b"Bad Request: invalid Content-Length")
        if length < 0:
            raise BodyError(400, b"Bad Request: invalid Content-Length")
        if length > MAX_BODY_BYTES:
            raise BodyError(413, b"Request body too large")
        return self.rfile.read(length) if length else None

    def _json_body(self):
        try:
            body = self._request_body()
        except BodyError as exc:
            self.close_connection = True
            self._send(exc.status, exc.message)
            return None
        if body is None:
            return {}
        if len(body) > MAX_API_BODY_BYTES:
            self._send_json(413, {"error": "request body too large"})
            return None
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send_json(400, {"error": "invalid JSON body"})
            return None
        if isinstance(data, dict):
            return data
        # Valid JSON but not an object ([1,2], 123, "x", null): this
        # MUST still answer (B2). Returning None silently here made
        # callers treat it as "error already sent" and hang the
        # request (and its handler thread) forever.
        self._send_json(400, {"error": "JSON object required"})
        return None

    # -- auth -----------------------------------------------------------------
    def _session_token(self):
        raw = self.headers.get("Cookie", "")
        if not raw:
            return ""
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except Exception:
            return ""
        morsel = cookie.get(SESSION_COOKIE)
        return morsel.value if morsel else ""

    def _require_auth(self):
        if not PANEL_PASSWORD:
            self._send_json(503, {"error": "panel disabled: PANEL_PASSWORD is not set"})
            return False
        if not session_valid(self._session_token()):
            self._send_json(401, {"error": "login required"})
            return False
        return True

    # -- API handlers -----------------------------------------------------------
    def _api_login(self):
        if not PANEL_PASSWORD:
            self._send_json(503, {"error": "panel disabled: PANEL_PASSWORD is not set"})
            return
        ip = self.client_address[0]
        if login_rate_limited(ip):
            self._send_json(429, {"error": "too many failed attempts; try again later"})
            return
        data = self._json_body()
        if data is None:
            return
        password = data.get("password", "")
        if not isinstance(password, str) or not hmac.compare_digest(
                password.encode("utf-8"), PANEL_PASSWORD.encode("utf-8")):
            login_failed(ip)
            self._send_json(401, {"error": "wrong password"})
            return
        if totp_enabled():
            # v5: password is only the first factor. Hand back a
            # short-lived pre-auth token; the session is minted by
            # /panel/api/login/totp after a valid code (or recovery
            # code). No cookie is set here.
            preauth = secrets.token_urlsafe(32)
            with _state_lock:
                _preauth[preauth] = time.time() + 300
            self._send_json(200, {"ok": True, "totp_required": True,
                                  "preauth": preauth})
            return
        self._start_session(ip)

    def _start_session(self, ip):
        token = secrets.token_urlsafe(32)
        with _state_lock:
            _sessions[token] = time.time() + SESSION_TTL
            _login_fails.pop(ip, None)
        self._send_json(200, {"ok": True},
                        [("Set-Cookie", self._session_cookie(token, SESSION_TTL))])

    def _api_login_totp(self):
        """Second login step (v5): exchange a pre-auth token + a TOTP
        or recovery code for a real session. Rate-limited with the
        same per-IP failure budget as the password step."""
        if not PANEL_PASSWORD:
            self._send_json(503, {"error": "panel disabled: PANEL_PASSWORD is not set"})
            return
        ip = self.client_address[0]
        if login_rate_limited(ip):
            self._send_json(429, {"error": "too many failed attempts; try again later"})
            return
        data = self._json_body()
        if data is None:
            return
        preauth = data.get("preauth", "")
        code = data.get("code", "")
        with _state_lock:
            expiry = _preauth.get(preauth) if isinstance(preauth, str) else None
            if expiry is not None and expiry >= time.time():
                _preauth.pop(preauth, None)
                valid_preauth = True
            else:
                valid_preauth = False
        state = totp_load()
        ok = False
        if valid_preauth and state.get("enabled") and state.get("secret") \
                and isinstance(code, str):
            if totp_verify(state["secret"], code, state):
                totp_save(state)
                ok = True
            elif totp_use_recovery_code(state, code):
                totp_save(state)
                ok = True
        if not ok:
            login_failed(ip)
            self._send_json(401, {"error": "invalid code or expired login step"})
            return
        self._start_session(ip)

    def _session_cookie(self, value, max_age):
        # Secure is set when the edge says the client leg is HTTPS
        # (Railway terminates TLS and forwards X-Forwarded-Proto);
        # plain-HTTP local use keeps working without it.
        cookie = "%s=%s; HttpOnly; Path=/; SameSite=Strict; Max-Age=%d" % (
            SESSION_COOKIE, value, max_age)
        if (self.headers.get("X-Forwarded-Proto") or "").lower() == "https":
            cookie += "; Secure"
        return cookie

    def _api_logout(self):
        token = self._session_token()
        with _state_lock:
            _sessions.pop(token, None)
        self._send_json(200, {"ok": True},
                        [("Set-Cookie", self._session_cookie("", 0))])

    def _api_status(self):
        if not self._require_auth():
            return
        eff = effective_settings()
        host, port = public_endpoint()
        stats = telemt_stats()
        body = {
            "telemt_version": TELEMT_VERSION,
            "uptime_seconds": int(time.time() - STARTED_AT),
            "sponsor_enabled": bool(eff["sponsor_enabled"]),
            "ad_tag_set": bool(eff["ad_tag"]),
            "tls_domain": eff["tls_domain"],
            "tls_domains": list(eff["tls_domains"]),
            "sni_pool": SNI_POOL,
            "web_enabled": bool(eff["web_enabled"]),
            "web_fqdn": eff["web_fqdn"],
            "unknown_sni_mask": bool(eff["unknown_sni_mask"]),
            "support_handle": eff["support_handle"],
            "promotion_done": bool(eff["promotion_done"]),
            "sponsor_tested": bool(eff["sponsor_tested"]),
            "public_host": host,
            "public_port": port,
            "restart_required": eff["restart_required"],
            # Compact security-posture checklist (S8), computed from
            # the effective configuration — rendered on the Settings
            # screen so the audit lives in the panel, not in a doc.
            "posture": {
                "panel_password_set": bool(PANEL_PASSWORD),
                "api_loopback": True,  # entrypoint binds [server.api] to 127.0.0.1
                "api_token_set": bool(TELEMT_API_TOKEN),
                "unknown_sni_mask": bool(eff["unknown_sni_mask"]),
                "sponsor_ready": bool(eff["sponsor_enabled"] and eff["ad_tag"]),
                "settings_pending": bool(eff["restart_required"]),
                "totp_enabled": totp_enabled(),
            },
            "panel_users_count": len(load_panel_users()),
            # "api" = numbers below come from Telemt's Control API;
            # "probe" = API unreachable, only the TCP probe ran and the
            # stat fields are null. The UI labels the two honestly.
            "stats_source": "api" if stats is not None else "probe",
            "connections_total": None,
            "connections_bad_total": None,
            "configured_users": None,
            "active_connections": None,
            "total_octets": None,
            "users": None,
        }
        if stats is not None:
            body["engine_up"] = True
            if isinstance(stats["uptime_seconds"], (int, float)):
                body["uptime_seconds"] = int(stats["uptime_seconds"])
            for key in ("connections_total", "connections_bad_total",
                        "configured_users", "active_connections",
                        "total_octets", "users"):
                body[key] = stats[key]
        else:
            body["engine_up"] = engine_up()
        self._send_json(200, body)

    def _api_version(self):
        if not self._require_auth():
            return
        latest = fetch_latest_telemt_version()
        if latest is None:
            self._send_json(200, {"current": TELEMT_VERSION,
                                  "latest": "unknown",
                                  "update_available": None})
            return
        current_t = _version_tuple(TELEMT_VERSION)
        latest_t = _version_tuple(latest)
        if current_t is not None and latest_t is not None:
            update = latest_t > current_t
        else:
            update = latest != TELEMT_VERSION
        self._send_json(200, {"current": TELEMT_VERSION,
                              "latest": latest,
                              "update_available": update})

    def _api_links(self):
        if not self._require_auth():
            return
        payload = build_links(effective_settings())
        # The plain core secret, for the setup wizard's @MTProxybot
        # registration copy buttons. This response is session-gated
        # and the ee/dd links in it already embed the same secret,
        # so nothing new is exposed.
        payload["core_secret"] = USER_SECRET
        self._send_json(200, payload)

    # -- per-user management (v5) ----------------------------------------------
    def _user_view(self, name, entry, row, used, eff):
        """One user object for the admin list: store fields (managed
        users) merged over engine fields, live counters, and links
        (engine-derived when the API is up, locally computed
        otherwise)."""
        managed = entry is not None
        merged = dict(entry or {})
        if row is not None:
            for key in ("enabled", "data_quota_bytes", "quota_period",
                        "expiration_rfc3339", "max_tcp_conns",
                        "max_unique_ips", "user_ad_tag",
                        "rate_limit_up_bps", "rate_limit_down_bps"):
                if key not in merged and row.get(key) is not None:
                    merged[key] = row[key]
            links = user_links_from_api(row)
            total = row.get("total_octets")
            conns = row.get("current_connections")
            active_ips = row.get("active_unique_ips")
        else:
            links = user_links_local(name, merged, eff) if managed \
                else {"ee": [], "dd": []}
            total = None
            conns = None
            active_ips = None
        quota = merged.get("data_quota_bytes")
        remaining = None
        if isinstance(quota, (int, float)) and quota:
            remaining = max(0, quota - (used or 0))
        return {
            "username": name,
            "managed": managed,
            "is_core": name == "user",
            "secret": merged.get("secret") if managed else None,
            "enabled": merged.get("enabled", True) is not False,
            "data_quota_bytes": quota,
            "quota_period": merged.get("quota_period"),
            "expiration_rfc3339": merged.get("expiration_rfc3339"),
            "max_tcp_conns": merged.get("max_tcp_conns"),
            "max_unique_ips": merged.get("max_unique_ips"),
            "rate_limit_up_bps": merged.get("rate_limit_up_bps"),
            "rate_limit_down_bps": merged.get("rate_limit_down_bps"),
            "user_ad_tag": merged.get("user_ad_tag"),
            "used_bytes": used,
            "quota_remaining_bytes": remaining,
            "total_octets": total,
            "current_connections": conns,
            "active_unique_ips": active_ips,
            "links": links,
            "page_path": ("/u/" + entry["page_token"])
                         if managed and entry.get("page_token") else None,
        }

    def _api_users_list(self):
        if not self._require_auth():
            return
        eff = effective_settings()
        store = load_panel_users()
        rows = telemt_users()
        used_map = telemt_quota_used()
        out = []
        seen = set()
        if rows:
            for name in rows:
                row = rows[name]
                used = used_map.get(name, row.get("total_octets"))
                out.append(self._user_view(name, store.get(name), row, used, eff))
                seen.add(name)
        for name in store:
            if name not in seen:
                out.append(self._user_view(name, store[name], None,
                                           used_map.get(name), eff))
        out.sort(key=lambda u: (not u["is_core"], u["username"]))
        self._send_json(200, {"users": out, "api_available": rows is not None})

    def _api_user_create(self):
        if not self._require_auth():
            return
        data = self._json_body()
        if data is None:
            return
        store = load_panel_users()
        name = data.get("username")
        problem = validate_new_username(name, store)
        if problem:
            self._send_json(400, {"error": problem})
            return
        fields, errors = validate_user_fields(data, for_create=True)
        if errors:
            self._send_json(400, {"error": "; ".join(errors)})
            return
        entry = user_store_entry(fields)
        api_body = {"username": name}
        api_body.update({k: v for k, v in entry.items() if k != "page_token"})
        status, resp = _telemt_api_call("POST", "/v1/users", api_body)
        api_ok = status in (200, 201, 202) and resp is not None
        if api_ok and isinstance(resp, dict) and is_hex32(resp.get("secret") or ""):
            entry["secret"] = resp["secret"].lower()
        store[name] = entry
        try:
            persist_panel_users(store)
        except OSError:
            self._send_json(500, {"error": "could not write the users file"})
            return
        self._send_json(200, {
            "ok": True,
            "applied_via": "api" if api_ok else "file",
            "restart_required": not api_ok,
            "user": self._user_view(name, entry, None, None, effective_settings()),
        })

    def _api_user_update(self, name):
        if not self._require_auth():
            return
        data = self._json_body()
        if data is None:
            return
        store = load_panel_users()
        existing = store.get(name)
        if existing is None:
            self._send_json(404, {"error": "not a panel-managed user"})
            return
        data = dict(data)
        data["_current_quota"] = existing.get("data_quota_bytes")
        fields, errors = validate_user_fields(data, for_create=False)
        if errors:
            self._send_json(400, {"error": "; ".join(errors)})
            return
        quoted = urllib.parse.quote(name, safe="")
        api_ok = True
        if "secret" in fields:
            # A secret change is a rotation on the engine.
            status, resp = _telemt_api_call(
                "POST", "/v1/users/%s/rotate-secret" % quoted,
                {"secret": fields["secret"]})
            api_ok = status in (200, 201, 202) and resp is not None
        patch = {k: v for k, v in fields.items() if k != "secret"}
        if patch:
            status, resp = _telemt_api_call("PATCH", "/v1/users/%s" % quoted, patch)
            api_ok = api_ok and status in (200, 201, 202) and resp is not None
        entry = user_store_entry(fields, existing)
        store[name] = entry
        try:
            persist_panel_users(store)
        except OSError:
            self._send_json(500, {"error": "could not write the users file"})
            return
        self._send_json(200, {
            "ok": True,
            "applied_via": "api" if api_ok else "file",
            "restart_required": not api_ok,
            "user": self._user_view(name, entry, None, None, effective_settings()),
        })

    def _api_user_action(self, name, action):
        if not self._require_auth():
            return
        store = load_panel_users()
        if name not in store:
            self._send_json(404, {"error": "not a panel-managed user"})
            return
        quoted = urllib.parse.quote(name, safe="")
        if action == "delete":
            status, resp = _telemt_api_call("DELETE", "/v1/users/%s" % quoted)
            api_ok = status in (200, 202, 204, 404)
            del store[name]
            try:
                persist_panel_users(store)
            except OSError:
                self._send_json(500, {"error": "could not write the users file"})
                return
            self._send_json(200, {"ok": True,
                                  "applied_via": "api" if api_ok else "file",
                                  "restart_required": not api_ok})
            return
        if action == "rotate":
            data = self._json_body()
            if data is None:
                return
            chosen = data.get("secret")
            if chosen is not None and (not isinstance(chosen, str)
                                       or not is_hex32(chosen)):
                self._send_json(400, {"error": "secret must be exactly 32 hex characters"})
                return
            body = {"secret": chosen.lower()} if chosen else {}
            status, resp = _telemt_api_call(
                "POST", "/v1/users/%s/rotate-secret" % quoted, body)
            api_ok = status in (200, 201, 202) and resp is not None
            new_secret = None
            if api_ok and isinstance(resp, dict) and is_hex32(resp.get("secret") or ""):
                new_secret = resp["secret"].lower()
            if new_secret is None:
                new_secret = chosen.lower() if chosen else secrets.token_hex(16)
            store[name] = user_store_entry({"secret": new_secret}, store[name])
            try:
                persist_panel_users(store)
            except OSError:
                self._send_json(500, {"error": "could not write the users file"})
                return
            self._send_json(200, {"ok": True, "secret": new_secret,
                                  "applied_via": "api" if api_ok else "file",
                                  "restart_required": not api_ok})
            return
        if action in ("enable", "disable", "reset-quota"):
            status, resp = _telemt_api_call(
                "POST", "/v1/users/%s/%s" % (quoted, action))
            api_ok = status in (200, 201, 202) and resp is not None
            if action in ("enable", "disable"):
                store[name] = user_store_entry(
                    {"enabled": action == "enable"}, store[name])
                try:
                    persist_panel_users(store)
                except OSError:
                    self._send_json(500, {"error": "could not write the users file"})
                    return
            self._send_json(200, {"ok": True,
                                  "applied_via": "api" if api_ok else "file",
                                  "restart_required": not api_ok})
            return
        self._send_json(404, {"error": "unknown user action"})

    def _api_user_page_rotate(self, name):
        """Mint a fresh page token for a managed user (the old /u/
        link dies immediately)."""
        if not self._require_auth():
            return
        store = load_panel_users()
        if name not in store:
            self._send_json(404, {"error": "not a panel-managed user"})
            return
        entry = dict(store[name])
        entry["page_token"] = secrets.token_urlsafe(24)
        store[name] = entry
        try:
            persist_panel_users(store)
        except OSError:
            self._send_json(500, {"error": "could not write the users file"})
            return
        self._send_json(200, {"ok": True, "page_path": "/u/" + entry["page_token"]})

    # -- panel 2FA (v5) ---------------------------------------------------------
    def _api_totp_get(self):
        if not self._require_auth():
            return
        state = totp_load()
        self._send_json(200, {
            "enabled": bool(state.get("enabled") and state.get("secret")),
            "pending": bool(state.get("pending_secret")),
            "recovery_codes_left": len(state.get("recovery_hashes") or []),
        })

    def _api_totp_setup(self):
        if not self._require_auth():
            return
        state = totp_load()
        if state.get("enabled"):
            self._send_json(400, {"error": "2FA is already enabled; disable it first to change the secret"})
            return
        secret = totp_new_secret()
        state["pending_secret"] = secret
        try:
            totp_save(state)
        except OSError:
            self._send_json(500, {"error": "could not write the 2FA state"})
            return
        self._send_json(200, {"secret": secret,
                              "otpauth_uri": totp_otpauth_uri(secret, "panel")})

    def _api_totp_enable(self):
        if not self._require_auth():
            return
        data = self._json_body()
        if data is None:
            return
        state = totp_load()
        pending = state.get("pending_secret")
        if not pending:
            self._send_json(400, {"error": "start setup first"})
            return
        if not totp_verify(pending, data.get("code", ""), state):
            self._send_json(401, {"error": "code does not match; check the authenticator clock"})
            return
        codes = ["%s-%s" % (secrets.token_hex(3), secrets.token_hex(3))
                 for _ in range(8)]
        state["enabled"] = True
        state["secret"] = pending
        state.pop("pending_secret", None)
        state["recovery_hashes"] = [_recovery_code_hash(c) for c in codes]
        try:
            totp_save(state)
        except OSError:
            self._send_json(500, {"error": "could not write the 2FA state"})
            return
        self._send_json(200, {"ok": True, "recovery_codes": codes})

    def _api_totp_disable(self):
        if not self._require_auth():
            return
        data = self._json_body()
        if data is None:
            return
        password = data.get("password", "")
        if not isinstance(password, str) or not hmac.compare_digest(
                password.encode("utf-8"), PANEL_PASSWORD.encode("utf-8")):
            self._send_json(401, {"error": "wrong password"})
            return
        state = totp_load()
        code = data.get("code", "")
        ok = totp_verify(state.get("secret", ""), code, state) \
            or totp_use_recovery_code(state, code)
        if not ok:
            self._send_json(401, {"error": "invalid code"})
            return
        try:
            os.unlink(totp_path())
        except OSError:
            totp_save({})
        self._send_json(200, {"ok": True})

    # -- encrypted backup / restore (v5) -----------------------------------------
    _BACKUP_SETTINGS_KEYS = ("sponsor_enabled", "ad_tag", "tls_domain",
                             "tls_domains", "web_enabled", "web_fqdn",
                             "unknown_sni_mask", "support_handle",
                             "promotion_done", "sponsor_tested")

    def _api_backup_export(self):
        if not self._require_auth():
            return
        data = self._json_body()
        if data is None:
            return
        passphrase = data.get("passphrase", "")
        if not isinstance(passphrase, str) or len(passphrase) < 10:
            self._send_json(400, {"error": "passphrase must be at least 10 characters"})
            return
        eff = effective_settings()
        host, port = public_endpoint()
        bundle = {
            "app": "meowstable-backup-plaintext",
            "version": 1,
            "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "telemt_version": TELEMT_VERSION,
            "settings": {k: eff[k] for k in self._BACKUP_SETTINGS_KEYS},
            "users": load_panel_users(),
            "core_secret": USER_SECRET,
            "landing": {
                "public_host": host, "public_port": port,
                "tls_domain": eff["tls_domain"],
                "tls_domains": list(eff["tls_domains"]),
                "web_fqdn": eff["web_fqdn"],
                "support_handle": eff["support_handle"],
            },
        }
        envelope = backup_encrypt(
            json.dumps(bundle, indent=1, sort_keys=True).encode("utf-8"),
            passphrase)
        body = (json.dumps(envelope, indent=2, sort_keys=True) + "\n").encode("utf-8")
        self._send(200, body, "application/json; charset=utf-8", [
            ("Content-Disposition",
             'attachment; filename="meowstable-backup.json"'),
            ("Cache-Control", "no-store"),
        ])

    def _api_backup_import(self):
        if not self._require_auth():
            return
        data = self._json_body()
        if data is None:
            return
        passphrase = data.get("passphrase", "")
        envelope = data.get("bundle")
        if not isinstance(passphrase, str) or not isinstance(envelope, dict):
            self._send_json(400, {"error": "passphrase and bundle are required"})
            return
        plaintext = backup_decrypt(envelope, passphrase)
        if plaintext is None:
            self._send_json(400, {"error": "cannot decrypt the backup (wrong passphrase or damaged file)"})
            return
        try:
            bundle = json.loads(plaintext.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send_json(400, {"error": "backup plaintext is not valid JSON"})
            return
        if not isinstance(bundle, dict) \
                or bundle.get("app") != "meowstable-backup-plaintext" \
                or not isinstance(bundle.get("settings"), dict) \
                or not isinstance(bundle.get("users"), dict):
            self._send_json(400, {"error": "backup structure is not recognized"})
            return
        settings_clean, errors = validate_settings(bundle["settings"])
        if errors:
            self._send_json(400, {"error": "backup settings invalid: " + "; ".join(errors)})
            return
        store = {}
        for name, entry in bundle["users"].items():
            problem = validate_new_username(name, store)
            if problem:
                self._send_json(400, {"error": "backup user %r: %s" % (name, problem)})
                return
            if not isinstance(entry, dict):
                self._send_json(400, {"error": "backup user %r is malformed" % name})
                return
            fields, errors = validate_user_fields(entry, for_create=True)
            if errors:
                self._send_json(400, {"error": "backup user %r: %s" % (name, "; ".join(errors))})
                return
            if is_hex32(entry.get("secret") or ""):
                fields["secret"] = entry["secret"].lower()
            restored = user_store_entry(fields)
            if isinstance(entry.get("page_token"), str) and entry["page_token"]:
                restored["page_token"] = entry["page_token"]
            store[name] = restored
        try:
            persist_settings(settings_clean)
            persist_panel_users(store)
        except OSError:
            self._send_json(500, {"error": "could not write the restored state"})
            return
        # Best-effort live sync: re-create the users on the engine and
        # reload for the settings. Anything that fails is already in
        # the files and applies at the next restart.
        synced = 0
        for name, entry in store.items():
            body = {"username": name}
            body.update({k: v for k, v in entry.items() if k != "page_token"})
            status, resp = _telemt_api_call("POST", "/v1/users", body)
            if status in (200, 201, 202) and resp is not None:
                synced += 1
        reloaded = telemt_api_reload()
        self._send_json(200, {
            "ok": True,
            "users_restored": len(store),
            "users_synced_live": synced,
            "settings_applied_via": "reload" if reloaded else None,
            "restart_required": (not reloaded) or synced != len(store),
            "core_secret_in_backup": bool(bundle.get("core_secret")),
        })

    # -- public per-user page (v5) ------------------------------------------------
    def _user_page(self, token):
        name, entry = find_user_by_token(token)
        if name is None:
            self._send(404, USER_PAGE_404_HTML.encode("utf-8"),
                       "text/html; charset=utf-8")
            return
        eff = effective_settings()
        rows = telemt_users()
        row = rows.get(name) if rows else None
        used = telemt_quota_used().get(name)
        if used is None and row is not None:
            used = row.get("total_octets")
        view = self._user_view(name, entry, row, used, eff)
        body = render_user_page(view, eff["support_handle"]).encode("utf-8")
        self._send(200, body, "text/html; charset=utf-8",
                   [("Cache-Control", "no-store")])

    # -- deep health + doctor + history ---------------------------------------
    def _health_deep(self):
        """Unauthenticated like /health, but booleans only (S3): the
        watchdog learns whether the engine's Control API is alive,
        whether WEB is configured and whether settings are pending —
        never any value worth stealing."""
        eff = effective_settings()
        api_ok = telemt_api_health()
        self._send_json(200 if api_ok else 503, {
            "engine_api": api_ok,
            "web_configured": bool(eff["web_enabled"] and eff["web_fqdn"]),
            "settings_pending": bool(eff["restart_required"]),
        })

    def _api_history(self):
        if not self._require_auth():
            return
        self._send_json(200, {"points": history_read()})

    def _api_doctor(self):
        """On-demand health checklist (steal #1, after `mtg doctor`):
        turns «کار نمی‌کنه» into a diagnosis. Read-only; every check
        degrades to ok=false/None instead of raising."""
        if not self._require_auth():
            return
        eff = effective_settings()
        links = build_links(eff)
        checks = []

        api_ok = telemt_api_health()
        checks.append({
            "id": "engine_api", "label": "API داخلی موتور (Telemt)",
            "ok": api_ok,
            "detail": "موتور زنده است و به /v1/health پاسخ می‌دهد."
                      if api_ok else
                      "API موتور پاسخ نمی‌دهد؛ موتور خاموش یا گیر کرده است.",
        })
        tcp_ok = engine_up()
        checks.append({
            "id": "native_tcp", "label": "پورت نیتیو موتور (TCP)",
            "ok": tcp_ok,
            "detail": "پورت داخلی MTProxy اتصال می‌پذیرد." if tcp_ok else
                      "روی پورت داخلی موتور چیزی گوش نمی‌دهد.",
        })
        if eff["web_enabled"] and eff["web_fqdn"]:
            dns_ok = _dns_resolves(eff["web_fqdn"])
            decoy_ok = DECOY_OK and _http_ok("127.0.0.1", DECOY_PORT, "/")
            checks.append({
                "id": "web", "label": "لاین WEB (DNS + صفحه فریب)",
                "ok": bool(dns_ok and decoy_ok),
                "detail": "DNS دامنه WEB: %s · صفحه فریب داخلی: %s"
                          % ("درست" if dns_ok else "حل نمی‌شود",
                             "درست" if decoy_ok else "پاسخ نمی‌دهد"),
            })
        else:
            checks.append({
                "id": "web", "label": "لاین WEB",
                "ok": None,
                "detail": "لاین WEB خاموش است؛ این بررسی رد شد.",
            })
        sni_ok = bool(links.get("ee")) and bool(links.get("configured")) \
            and eff["tls_domain"] not in eff["tls_domains"]
        checks.append({
            "id": "sni_links", "label": "SNI و ساخت لینک‌ها",
            "ok": sni_ok,
            "detail": "لینک ee با SNI فعلی (%s) ساخته می‌شود."
                      % eff["tls_domain"] if sni_ok else
                      "لینک ee ساخته نمی‌شود (سکرت یا آدرس عمومی ناقص است) "
                      "یا دامنه اصلی داخل فهرست اضافه‌ها تکرار شده است.",
        })
        checks.append({
            "id": "settings_pending", "label": "تنظیمات در انتظار اعمال",
            "ok": not eff["restart_required"],
            "detail": "تنظیمات ذخیره‌شده‌ای در انتظار ری‌استارت نیست."
                      if not eff["restart_required"] else
                      "تنظیماتی ذخیره شده که هنوز اعمال نشده‌اند؛ "
                      "سرویس را ری‌استارت کنید.",
        })
        overall = all(c["ok"] for c in checks if c["ok"] is not None)
        self._send_json(200, {"ok": overall, "checks": checks})

    def _api_settings_get(self):
        if not self._require_auth():
            return
        eff = effective_settings()
        self._send_json(200, {
            "sponsor_enabled": bool(eff["sponsor_enabled"]),
            "ad_tag": eff["ad_tag"],
            "tls_domain": eff["tls_domain"],
            "tls_domains": list(eff["tls_domains"]),
            "web_enabled": bool(eff["web_enabled"]),
            "web_fqdn": eff["web_fqdn"],
            "unknown_sni_mask": bool(eff["unknown_sni_mask"]),
            "support_handle": eff["support_handle"],
            "promotion_done": bool(eff["promotion_done"]),
            "sponsor_tested": bool(eff["sponsor_tested"]),
            "restart_required": eff["restart_required"],
        })

    def _api_settings_post(self):
        if not self._require_auth():
            return
        data = self._json_body()
        if data is None:
            return
        settings, errors = validate_settings(data)
        if errors:
            self._send_json(400, {"error": "; ".join(errors)})
            return
        self._save_settings_and_respond(settings)

    def _api_settings_export(self):
        if not self._require_auth():
            return
        eff = effective_settings()
        payload = {
            "app": "meowstable-panel-settings",
            "version": 1,
            # Panel settings ONLY. The core USER_SECRET is deliberately
            # not part of this export (it is an env var, not a panel
            # setting) — the file still carries the ad_tag, so the UI
            # warns the operator to keep it private.
            "settings": {
                "sponsor_enabled": bool(eff["sponsor_enabled"]),
                "ad_tag": eff["ad_tag"],
                "tls_domain": eff["tls_domain"],
                "tls_domains": list(eff["tls_domains"]),
                "web_enabled": bool(eff["web_enabled"]),
                "web_fqdn": eff["web_fqdn"],
                "unknown_sni_mask": bool(eff["unknown_sni_mask"]),
                "support_handle": eff["support_handle"],
                "promotion_done": bool(eff["promotion_done"]),
                "sponsor_tested": bool(eff["sponsor_tested"]),
            },
        }
        body = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        self._send(200, body, "application/json; charset=utf-8", [
            ("Content-Disposition",
             'attachment; filename="panel-settings-export.json"'),
            ("Cache-Control", "no-store"),
        ])

    def _api_settings_import(self):
        if not self._require_auth():
            return
        data = self._json_body()
        if data is None:
            return
        candidate = data.get("settings")
        if not isinstance(candidate, dict):
            candidate = data
        settings, errors = validate_settings(candidate)
        if errors:
            self._send_json(400, {"error": "; ".join(errors)})
            return
        self._save_settings_and_respond(settings)

    def _save_settings_and_respond(self, settings):
        try:
            persist_settings(settings)
        except OSError as exc:
            self._send_json(500, {"error": "could not save settings: %s" % exc})
            return
        # Hot-apply attempt: entrypoint.sh regenerates telemt.toml only
        # at container start, but Telemt also watches/reloads its
        # config; a successful Control API reload clears the restart
        # banner. Any failure keeps the restart-required contract.
        if telemt_api_reload():
            self._send_json(200, {"ok": True, "restart_required": False,
                                  "applied_via": "reload",
                                  "settings": settings})
        else:
            self._send_json(200, {"ok": True, "restart_required": True,
                                  "applied_via": None,
                                  "settings": settings})

    # -- panel UI ---------------------------------------------------------------
    def _serve_panel(self):
        if self.command not in ("GET", "HEAD"):
            self._send(405, b"Method Not Allowed")
            return
        if not PANEL_PASSWORD:
            self._send(503, b"Panel disabled: set PANEL_PASSWORD to enable the admin panel.")
            return
        if PANEL_UI_HTML is None:
            self._send(500, b"Panel UI file (panel_ui.html) not found.")
            return
        # The UI is one self-contained page (inline script/style,
        # data: fonts/icons/manifest, same-origin fetch), so a strict
        # CSP costs nothing and blocks any injected markup from
        # phoning out (audit missing-feature #2).
        csp = ("default-src 'none'; script-src 'unsafe-inline'; "
               "style-src 'unsafe-inline'; font-src data:; img-src data:; "
               "manifest-src data:; connect-src 'self'; base-uri 'none'; "
               "form-action 'self'; frame-ancestors 'none'")
        self._send(200, PANEL_UI_HTML, "text/html; charset=utf-8",
                   [("Content-Security-Policy", csp)])

    # -- main dispatch ------------------------------------------------------------
    def _handle(self):
        path = (self.path or "").split("?", 1)[0]
        if path in ("/health", "/health/"):
            self._send(200, b"ok")
            return
        if path in ("/health/deep", "/health/deep/"):
            self._health_deep()
            return
        if path in ("/panel", "/panel/"):
            self._serve_panel()
            return
        if path.startswith("/u/") and self.command in ("GET", "HEAD"):
            # Public per-user page (v5): the unguessable token in the
            # path is the only credential; checked BEFORE the decoy/
            # relay fallthrough so it works with WEB on or off.
            self._user_page(path[3:].split("/", 1)[0])
            return
        if path == "/panel/api/login" and self.command == "POST":
            self._api_login()
            return
        if path == "/panel/api/login/totp" and self.command == "POST":
            self._api_login_totp()
            return
        if path == "/panel/api/logout" and self.command == "POST":
            self._api_logout()
            return
        if path == "/panel/api/status" and self.command == "GET":
            self._api_status()
            return
        if path == "/panel/api/links" and self.command == "GET":
            self._api_links()
            return
        if path == "/panel/api/settings" and self.command == "GET":
            self._api_settings_get()
            return
        if path == "/panel/api/settings" and self.command == "POST":
            self._api_settings_post()
            return
        if path == "/panel/api/settings/export" and self.command == "GET":
            self._api_settings_export()
            return
        if path == "/panel/api/settings/import" and self.command == "POST":
            self._api_settings_import()
            return
        if path == "/panel/api/version" and self.command == "GET":
            self._api_version()
            return
        if path == "/panel/api/doctor" and self.command == "GET":
            self._api_doctor()
            return
        if path == "/panel/api/history" and self.command == "GET":
            self._api_history()
            return
        if path == "/panel/api/users" and self.command == "GET":
            self._api_users_list()
            return
        if path == "/panel/api/users" and self.command == "POST":
            self._api_user_create()
            return
        if path.startswith("/panel/api/users/"):
            rest = path[len("/panel/api/users/"):]
            parts = [p for p in rest.split("/") if p]
            if len(parts) == 1 and self.command == "PATCH":
                self._api_user_update(urllib.parse.unquote(parts[0]))
                return
            if len(parts) == 2 and self.command == "POST" \
                    and parts[1] in ("rotate", "enable", "disable",
                                     "reset-quota", "delete"):
                self._api_user_action(urllib.parse.unquote(parts[0]), parts[1])
                return
            if len(parts) == 2 and self.command == "POST" \
                    and parts[1] == "page-token":
                self._api_user_page_rotate(urllib.parse.unquote(parts[0]))
                return
        if path == "/panel/api/totp" and self.command == "GET":
            self._api_totp_get()
            return
        if path == "/panel/api/totp/setup" and self.command == "POST":
            self._api_totp_setup()
            return
        if path == "/panel/api/totp/enable" and self.command == "POST":
            self._api_totp_enable()
            return
        if path == "/panel/api/totp/disable" and self.command == "POST":
            self._api_totp_disable()
            return
        if path == "/panel/api/backup/export" and self.command == "POST":
            self._api_backup_export()
            return
        if path == "/panel/api/backup/import" and self.command == "POST":
            self._api_backup_import()
            return
        if path.startswith("/panel/api/") or path.startswith("/panel"):
            self._send_json(404, {"error": "not found"})
            return
        if not effective_settings()["web_enabled"]:
            self._send(200, DECOY_HTML, "text/html; charset=utf-8")
            return
        self._relay()

    # -- WEB relay (unchanged behaviour) -------------------------------------------
    def _relay(self):
        eff = effective_settings()
        try:
            body = self._request_body()
        except BodyError as exc:
            self.close_connection = True
            self._send(exc.status, exc.message)
            return
        headers = {
            k: v for k, v in self.headers.items()
            if k.lower() not in HOP_BY_HOP
            and k.lower() not in ("host", "content-length")
        }
        # http.client sets Content-Length from the (possibly de-chunked)
        # body itself, so the forwarded length always matches the body.
        # The Cloudflare Worker (our real TLS terminator) sets
        # X-Forwarded-For to the client IP; keep its first entry. Only
        # fall back to the immediate peer when no header arrived.
        prior = self.headers.get("X-Forwarded-For")
        headers["X-Forwarded-For"] = (
            prior.split(",")[0].strip() if prior else self.client_address[0]
        )
        # Telemt selects the WEB vhost by Host; behind the Railway domain
        # the original Host is lost, so restore the public WEB hostname.
        if eff["web_fqdn"]:
            headers["Host"] = eff["web_fqdn"]
        conn = http.client.HTTPConnection("127.0.0.1", WEB_RELAY_PORT, timeout=300)
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
        except OSError:
            self._send(502, b"Bad Gateway: WEB listener unavailable")
            return
        finally:
            conn.close()
        self.send_response(resp.status, resp.reason)
        for k, v in resp.getheaders():
            if k.lower() not in HOP_BY_HOP and k.lower() != "content-length":
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    do_GET = _handle
    do_HEAD = _handle
    do_POST = _handle
    do_PUT = _handle
    do_DELETE = _handle
    do_PATCH = _handle


# Set by main(): whether the loopback decoy origin is serving. The
# decoy is auxiliary (Telemt's WEB decoy upstream); the doctor reads
# this so a dead decoy shows as a failed WEB check, not a dead panel.
DECOY_OK = False


def main():
    global DECOY_OK
    # Bind the panel server FIRST (B1): /health and the admin API are
    # what supervision and Railway depend on. The decoy bind used to
    # run first with no error handling, so anything holding the fixed
    # decoy port (a predecessor panel still shutting down, a second
    # instance) killed the whole process before /health existed.
    panel = ThreadingHTTPServer(("0.0.0.0", PANEL_PORT), PanelHandler)
    decoy = None
    for attempt in range(5):
        try:
            decoy = ThreadingHTTPServer(("127.0.0.1", DECOY_PORT), DecoyHandler)
            break
        except OSError as exc:
            if attempt == 4:
                sys.stderr.write(
                    "[panel] WARNING: decoy origin port %d unavailable "
                    "(%s); continuing WITHOUT the decoy origin — /health "
                    "and the admin panel stay up, the WEB decoy degrades.\n"
                    % (DECOY_PORT, exc))
                sys.stderr.flush()
            else:
                time.sleep(1)  # a predecessor may still be releasing it
    if decoy is not None:
        DECOY_OK = True
        threading.Thread(target=decoy.serve_forever, daemon=True).start()
    threading.Thread(target=_history_loop, daemon=True).start()
    if CANARY_ENABLED:
        threading.Thread(target=_canary_loop, daemon=True).start()
    eff = effective_settings()
    sys.stderr.write(
        "[panel] listening on :%d (decoy origin on 127.0.0.1:%d %s, web=%s, admin=%s, canary=%s)\n"
        % (PANEL_PORT, DECOY_PORT, "up" if DECOY_OK else "DOWN",
           eff["web_enabled"], bool(PANEL_PASSWORD), CANARY_ENABLED)
    )
    panel.serve_forever()


if __name__ == "__main__":
    main()
