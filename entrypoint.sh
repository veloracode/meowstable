#!/usr/bin/env bash
# MeowStable entrypoint: validate env, generate telemt.toml, download the
# pinned Telemt binary, print the client links once, then run Telemt.
#
# Required/optional environment:
#   USER_SECRET      32 hex chars. If empty, one is generated ONCE and
#                    persisted to $DATA_DIR/secret (0600), then reused on
#                    every later boot. Set it explicitly to control it.
#   EXTRA_SECRETS    Comma list of name:secret pairs (name = lowercase
#                    slug, secret = 32 hex) added as extra [access.users]
#                    entries, so each group gets its own revocable links.
#   AD_TAG           32 hex chars from @MTProxybot (optional).
#   SPONSOR_ENABLED  "true" requires AD_TAG and enables use_middle_proxy.
#   TLS_DOMAIN       FakeTLS SNI domain (default: www.microsoft.com).
#   TLS_DOMAINS      Comma list of EXTRA FakeTLS SNI domains served
#                    alongside TLS_DOMAIN (written as [censorship]
#                    tls_domains, primary first). Add the OLD domain here
#                    when rotating so old ee links keep working.
#   UNKNOWN_SNI_MASK "true" writes unknown_sni_action = "mask" so clients
#                    still holding an OLD ee link after an SNI rotation are
#                    masked instead of dropped (default: off).
#   TELEMT_API_PORT  Loopback port for Telemt's Control API ([server.api],
#                    default 9277). panel.py polls it for real stats and
#                    hot-applies settings; it is never exposed publicly.
#   TELEMT_API_TOKEN Optional Bearer token for the Control API. When
#                    set, the config requires it (auth_header) and
#                    panel.py sends it on every API call.
#   REQUIRE_SHA      "1" makes an empty TELEMT_SHA256 a hard boot
#                    failure instead of a warning (see the pin block).
#   PUBLIC_HOST      Public host/IP clients connect to (for printed links
#                    and [general.links]). On Railway: the TCP proxy domain.
#   PUBLIC_PORT      Public port clients connect to. On Railway: the TCP
#                    proxy port.
#   MTPROXY_PORT     Internal Telemt listen port (default 3128; point the
#                    Railway TCP proxy at this port).
#   PORT             Railway-assigned HTTP port for the health/panel server.
#   PANEL_PORT       Overrides PORT for the panel server.
#   WEB_ENABLED      "true" enables Telemt WEB mode (Lane B).
#   WEB_FQDN         Public hostname of the WEB endpoint (Cloudflare Worker).
#   WEB_PUBLIC_IP    Public IP WEB_FQDN resolves to (Telemt public_addr).
#                    If empty, the first A record of WEB_FQDN is used.
#   WEB_PORT         Internal Telemt WEB listener port (default 18080).
#   DATA_DIR         Writable runtime dir (default /data, falls back to
#                    /app/data when /data is not writable).
#   MEOWSTABLE_GENERATE_ONLY=1
#                    Validate + generate config, print its path, exit.
#                    Used by tests; never set in production.
set -eu

# ---------------------------------------------------------------------------
# PINNED UPSTREAM — bump the version line to upgrade Telemt.
# Upstream (github.com/telemt/telemt) publishes no checksum file, so the
# sha256 values below were computed by the kit maintainers from the
# official 3.5.17 release assets on 2026-12-09 (URLs:
# https://github.com/telemt/telemt/releases/download/3.5.17/<asset>).
# The x86_64-linux-gnu asset was additionally verified by executing the
# extracted binary ("telemt 3.5.17"). The download is verified against
# the pin for the asset being downloaded; TELEMT_SHA256 (env) overrides
# the built-in pin for that asset. REQUIRE_SHA=1 stays opt-in: it turns
# a *missing* pin into a hard boot failure instead of a warning.
# ---------------------------------------------------------------------------
TELEMT_VERSION="3.5.17"
TELEMT_SHA256_X86_64_GNU="0570762ddcd79530d666b09e955b955bb52c9e134cc8b8ed1a0f50ad28d58a0e"
TELEMT_SHA256_X86_64_MUSL="f1591635849e0aad31f147692b21726da2f49499aae3ece79f8760c92925133a"
TELEMT_SHA256_AARCH64_GNU="f0d3d06d029f2b21dc66a44069bcc7bd20d32fcb34b5867c5250cee647785de6"
TELEMT_SHA256_AARCH64_MUSL="c80b0159b41cf410b2a87cf62676d67a16a537bd7207602b60dd9ce56e14d1f6"
TELEMT_SHA256="${TELEMT_SHA256:-}"

# Hard gate (S8): an operator who sets REQUIRE_SHA=1 refuses to run a
# binary whose checksum is not pinned — fail here, before anything
# else. With the built-in pins above this only trips when a pin has
# been blanked out or the override was emptied deliberately.
if [ "${REQUIRE_SHA:-}" = "1" ] && [ -z "$TELEMT_SHA256" ] \
    && { [ -z "$TELEMT_SHA256_X86_64_GNU" ] || [ -z "$TELEMT_SHA256_X86_64_MUSL" ] \
      || [ -z "$TELEMT_SHA256_AARCH64_GNU" ] || [ -z "$TELEMT_SHA256_AARCH64_MUSL" ]; }; then
    printf '%s\n' "[meowstable] ERROR: REQUIRE_SHA=1 but no TELEMT_SHA256 pin is available — restore the built-in pins in entrypoint.sh or unset REQUIRE_SHA." >&2
    exit 1
fi

BIN_DIR="${MEOWSTABLE_BIN_DIR:-/usr/local/bin}"
CONFIG_NAME="telemt.toml"

log() { printf '%s\n' "[meowstable] $*"; }
die() { printf '%s\n' "[meowstable] ERROR: $*" >&2; exit 1; }

is_hex32() {
    case "$1" in
        *[!0-9a-fA-F]*) return 1 ;;
    esac
    [ "${#1}" -eq 32 ]
}

to_lower() { printf '%s' "$1" | tr 'A-F' 'a-f'; }

is_true() {
    case "$(printf '%s' "${1:-}" | tr 'A-Z' 'a-z')" in
        true|1|yes) return 0 ;;
        *) return 1 ;;
    esac
}

# Strict hostname check for values that land inside quoted TOML strings:
# ASCII letters/digits/hyphens/dots only, no empty labels, labels may not
# start or end with a hyphen. This keeps quotes, newlines and other TOML
# metacharacters out of the generated config.
valid_hostname() {
    case "$1" in
        ''|.*|*.|*..*|*[!A-Za-z0-9.-]*) return 1 ;;
        -*|*-|*.-*|*-.*) return 1 ;;
    esac
    [ "${#1}" -le 253 ]
}

check_port() {
    # $1 = variable name (for messages), $2 = value
    case "$2" in
        ''|*[!0-9]*) die "$1 must be a number." ;;
    esac
    if [ "$((10#$2))" -lt 1 ] || [ "$((10#$2))" -gt 65535 ]; then
        die "$1 must be between 1 and 65535."
    fi
}

# Slug for EXTRA_SECRETS user names: lowercase letters, digits, "_" and
# "-", starting with a letter or digit, max 32 chars. The name becomes a
# TOML key under [access.users], so nothing else may reach the config.
valid_slug() {
    case "$1" in
        ''|*[!a-z0-9_-]*|[-_]*) return 1 ;;
    esac
    [ "${#1}" -le 32 ]
}

# --- Panel-saved settings --------------------------------------------------
# The admin panel (panel.py) saves operator changes to panel-settings.json
# in the data dir. Apply them ONCE here, before any validation below, so
# the values flow through the same checks as environment variables. The
# file is then renamed to panel-settings.applied.json: its presence tells
# the panel the settings are live; a fresh panel-settings.json means
# "saved, waiting for a restart". A file that fails to parse is renamed
# to panel-settings.invalid.json instead (B7) and never shown as applied.
PANEL_SETTINGS_FILE="${PANEL_SETTINGS_FILE:-}"
if [ -z "$PANEL_SETTINGS_FILE" ]; then
    _ms_dir="${DATA_DIR:-/data}"
    if ! mkdir -p "$_ms_dir" 2>/dev/null || [ ! -w "$_ms_dir" ]; then
        _ms_dir="/app/data"
    fi
    PANEL_SETTINGS_FILE="$_ms_dir/panel-settings.json"
fi
export PANEL_SETTINGS_FILE
if [ -f "$PANEL_SETTINGS_FILE" ]; then
    log "Applying panel-saved settings from $PANEL_SETTINGS_FILE"
    # B7: a corrupt/unparseable settings file must NOT be silently
    # consumed and renamed to .applied (the panel would then show the
    # values as live while the engine runs the old config). The
    # emitter exits non-zero on any parse failure; the file is moved
    # aside to .invalid, loudly, and boot continues with env values.
    if _ms_env="$(python3 - "$PANEL_SETTINGS_FILE" <<'PYEOF'
import json, shlex, sys
try:
    with open(sys.argv[1]) as fh:
        s = json.load(fh)
    if not isinstance(s, dict):
        raise ValueError("settings root is not a JSON object")
except Exception as exc:
    sys.stderr.write(
        "[meowstable] ERROR: cannot parse panel settings %s: %s\n"
        % (sys.argv[1], exc))
    sys.exit(3)
def emit(name, value):
    print("%s=%s" % (name, shlex.quote(str(value))))
if isinstance(s.get("sponsor_enabled"), bool):
    emit("SPONSOR_ENABLED", "true" if s["sponsor_enabled"] else "false")
if isinstance(s.get("ad_tag"), str):
    emit("AD_TAG", s["ad_tag"])
if isinstance(s.get("tls_domain"), str):
    emit("TLS_DOMAIN", s["tls_domain"])
if isinstance(s.get("web_enabled"), bool):
    emit("WEB_ENABLED", "true" if s["web_enabled"] else "false")
if isinstance(s.get("web_fqdn"), str):
    emit("WEB_FQDN", s["web_fqdn"])
if isinstance(s.get("unknown_sni_mask"), bool):
    emit("UNKNOWN_SNI_MASK", "true" if s["unknown_sni_mask"] else "false")
if isinstance(s.get("tls_domains"), list):
    emit("TLS_DOMAINS", ",".join(
        d for d in s["tls_domains"] if isinstance(d, str)))
if isinstance(s.get("support_handle"), str):
    emit("SUPPORT_HANDLE", s["support_handle"])
PYEOF
)"; then
        eval "$_ms_env"
        mv "$PANEL_SETTINGS_FILE" "$PANEL_SETTINGS_FILE.applied"
    else
        log "ERROR: panel settings file is corrupt — moved aside to $PANEL_SETTINGS_FILE.invalid; continuing with environment values only."
        mv "$PANEL_SETTINGS_FILE" "$PANEL_SETTINGS_FILE.invalid"
    fi
    unset _ms_env
fi

# --- Data dir --------------------------------------------------------------
# Resolved early: the persisted core secret and the panel settings live
# here, and both are read before any config is generated.
DATA_DIR="${DATA_DIR:-/data}"
if ! mkdir -p "$DATA_DIR" 2>/dev/null || [ ! -w "$DATA_DIR" ]; then
    DATA_DIR="/app/data"
    mkdir -p "$DATA_DIR"
fi
CONFIG_PATH="$DATA_DIR/$CONFIG_NAME"

# --- USER_SECRET -----------------------------------------------------------
# Precedence: env wins; otherwise a secret persisted by an earlier boot
# is reused; otherwise one is generated ONCE and persisted (0600) so a
# redeploy can never silently rotate it and kill every distributed link.
USER_SECRET="${USER_SECRET:-}"
SECRET_FILE="$DATA_DIR/secret"
if [ -z "$USER_SECRET" ] && [ -f "$SECRET_FILE" ]; then
    USER_SECRET="$(tr -d ' \n\r' < "$SECRET_FILE")"
    log "USER_SECRET loaded from persisted file $SECRET_FILE"
fi
if [ -z "$USER_SECRET" ]; then
    USER_SECRET="$(od -A n -t x1 -N 16 /dev/urandom | tr -d ' \n')"
    ( umask 077; printf '%s' "$USER_SECRET" > "$SECRET_FILE" )
    log "=================================================================="
    log "USER_SECRET was not set. Generated one and persisted it to"
    log "$SECRET_FILE — later boots reuse it, so links stay stable."
    log "  USER_SECRET=$USER_SECRET"
    log "For full control, set USER_SECRET in the service variables."
    log "=================================================================="
fi
is_hex32 "$USER_SECRET" || die "USER_SECRET must be exactly 32 hex characters."
USER_SECRET="$(to_lower "$USER_SECRET")"

# --- Extra secrets (per-group users) ---------------------------------------
# EXTRA_SECRETS="family:<32hex>,friends:<32hex>" — each pair becomes an
# extra [access.users] entry, so one group's leaked link can be revoked
# without touching anyone else's. The name "user" is reserved for the
# core secret above.
EXTRA_USER_LINES=""
if [ -n "${EXTRA_SECRETS:-}" ]; then
    _seen_names=" "
    _old_ifs="$IFS"; IFS=','
    for _pair in $EXTRA_SECRETS; do
        IFS="$_old_ifs"
        [ -n "$_pair" ] || { IFS=','; continue; }
        _name="${_pair%%:*}"
        _secret="${_pair#*:}"
        [ "$_name" != "$_pair" ] || die "EXTRA_SECRETS entry '$_pair' is not in name:secret form."
        valid_slug "$_name" || die "EXTRA_SECRETS name '$_name' is not a valid slug (a-z, 0-9, _ and -, max 32 chars)."
        [ "$_name" != "user" ] || die "EXTRA_SECRETS name 'user' is reserved for the core secret."
        case "$_seen_names" in
            *" $_name "*) die "EXTRA_SECRETS name '$_name' is used twice." ;;
        esac
        _seen_names="$_seen_names$_name "
        is_hex32 "$_secret" || die "EXTRA_SECRETS secret for '$_name' must be exactly 32 hex characters."
        EXTRA_USER_LINES="$EXTRA_USER_LINES
$_name = \"$(to_lower "$_secret")\""
        IFS=','
    done
    IFS="$_old_ifs"
    unset _seen_names _old_ifs _pair _name _secret
fi

# --- Panel-managed users (v5) ----------------------------------------------
# panel.py's per-user management persists every panel-created user to
# panel-users.json in the data dir (the Control API applies changes
# live; this file is what makes them survive a restart, because the
# config below is regenerated from scratch on every boot). The emitter
# validates strictly and prints pre-formatted TOML fragments; ANY error
# moves the file to panel-users.json.invalid with a loud ERROR and the
# boot continues without panel users (same contract as B7 settings).
PANEL_USERS_FILE="${PANEL_USERS_FILE:-}"
if [ -z "$PANEL_USERS_FILE" ]; then
    PANEL_USERS_FILE="$DATA_DIR/panel-users.json"
fi
export PANEL_USERS_FILE
PANEL_USER_LINES=""
PANEL_USER_DISABLED_LINES=""
PANEL_USER_QUOTA_LINES=""
PANEL_USER_PERIOD_LINES=""
PANEL_USER_EXPIRY_LINES=""
PANEL_USER_CONNS_LINES=""
PANEL_USER_IPS_LINES=""
PANEL_USER_ADTAG_LINES=""
PANEL_USER_RATE_LINES=""
if [ -f "$PANEL_USERS_FILE" ]; then
    log "Applying panel-managed users from $PANEL_USERS_FILE"
    if _ms_users="$(python3 - "$PANEL_USERS_FILE" <<'PYEOF'
import json, os, re, shlex, sys
try:
    with open(sys.argv[1]) as fh:
        root = json.load(fh)
    if not isinstance(root, dict) or not isinstance(root.get("users"), dict):
        raise ValueError("users root is not a JSON object with a 'users' map")
except Exception as exc:
    sys.stderr.write(
        "[meowstable] ERROR: cannot parse panel users %s: %s\n"
        % (sys.argv[1], exc))
    sys.exit(3)

NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
EXPIRY_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")
extra_names = set()
for pair in os.environ.get("EXTRA_SECRETS", "").split(","):
    pair = pair.strip()
    if ":" in pair:
        extra_names.add(pair.split(":", 1)[0].strip())

def fail(msg):
    sys.stderr.write("[meowstable] ERROR: panel users: %s\n" % msg)
    sys.exit(3)

def qkey(name):
    return '"%s"' % name

def pos_int(value, field, name):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        fail("%s for user %r must be a positive integer" % (field, name))
    return value

users_lines, disabled, quota, periods = [], [], [], []
expiry, conns, ips, adtags, rates = [], [], [], [], []
for name in sorted(root["users"]):
    entry = root["users"][name]
    if not NAME_RE.match(name):
        fail("username %r is not [A-Za-z0-9_.-]{1,64}" % name)
    if name == "user":
        fail("username 'user' is reserved for the core secret")
    if name in extra_names:
        fail("username %r collides with an EXTRA_SECRETS user" % name)
    if not isinstance(entry, dict):
        fail("entry for user %r is not an object" % name)
    secret = entry.get("secret")
    if not isinstance(secret, str) or not HEX32_RE.match(secret):
        fail("secret for user %r must be exactly 32 hex characters" % name)
    users_lines.append('%s = "%s"' % (qkey(name), secret.lower()))
    if entry.get("enabled") is False:
        disabled.append("%s = false" % qkey(name))
    q = pos_int(entry.get("data_quota_bytes"), "data_quota_bytes", name)
    if q is not None:
        quota.append("%s = %d" % (qkey(name), q))
    period = entry.get("quota_period")
    if period is not None:
        if period not in ("daily", "weekly", "monthly"):
            fail("quota_period for user %r must be daily/weekly/monthly" % name)
        if q is None:
            fail("quota_period for user %r requires data_quota_bytes" % name)
        periods.append('%s = "%s"' % (qkey(name), period))
    exp = entry.get("expiration_rfc3339")
    if exp is not None:
        if not isinstance(exp, str) or not EXPIRY_RE.match(exp):
            fail("expiration_rfc3339 for user %r is not RFC3339" % name)
        expiry.append("%s = %s" % (qkey(name), exp))
    c = pos_int(entry.get("max_tcp_conns"), "max_tcp_conns", name)
    if c is not None:
        conns.append("%s = %d" % (qkey(name), c))
    i = pos_int(entry.get("max_unique_ips"), "max_unique_ips", name)
    if i is not None:
        ips.append("%s = %d" % (qkey(name), i))
    tag = entry.get("user_ad_tag")
    if tag is not None:
        if not isinstance(tag, str) or not HEX32_RE.match(tag):
            fail("user_ad_tag for user %r must be exactly 32 hex characters" % name)
        adtags.append('%s = "%s"' % (qkey(name), tag.lower()))
    up = entry.get("rate_limit_up_bps")
    down = entry.get("rate_limit_down_bps")
    if up is not None or down is not None:
        for label, v in (("rate_limit_up_bps", up), ("rate_limit_down_bps", down)):
            if v is not None and (isinstance(v, bool) or not isinstance(v, int)
                                  or v < 0 or v > 100000000000):
                fail("%s for user %r must be an integer in 0..100000000000"
                     % (label, name))
        up = up or 0
        down = down or 0
        if up == 0 and down == 0:
            fail("rate limits for user %r need at least one non-zero direction" % name)
        rates.append("%s = { up_bps = %d, down_bps = %d }" % (qkey(name), up, down))

def emit(var, lines):
    print("%s=%s" % (var, shlex.quote("\n".join(lines))))

emit("PANEL_USER_LINES", users_lines)
emit("PANEL_USER_DISABLED_LINES", disabled)
emit("PANEL_USER_QUOTA_LINES", quota)
emit("PANEL_USER_PERIOD_LINES", periods)
emit("PANEL_USER_EXPIRY_LINES", expiry)
emit("PANEL_USER_CONNS_LINES", conns)
emit("PANEL_USER_IPS_LINES", ips)
emit("PANEL_USER_ADTAG_LINES", adtags)
emit("PANEL_USER_RATE_LINES", rates)
PYEOF
)"; then
        eval "$_ms_users"
        log "Panel-managed users applied."
    else
        log "ERROR: panel users file is corrupt — moved aside to $PANEL_USERS_FILE.invalid; continuing without panel-managed users."
        mv "$PANEL_USERS_FILE" "$PANEL_USERS_FILE.invalid"
    fi
    unset _ms_users
fi

# --- Sponsor ---------------------------------------------------------------
SPONSOR_ENABLED="${SPONSOR_ENABLED:-false}"
AD_TAG="${AD_TAG:-}"
if [ -n "$AD_TAG" ]; then
    is_hex32 "$AD_TAG" || die "AD_TAG must be exactly 32 hex characters (from @MTProxybot)."
    AD_TAG="$(to_lower "$AD_TAG")"
fi
if is_true "$SPONSOR_ENABLED"; then
    [ -n "$AD_TAG" ] || die "SPONSOR_ENABLED=true requires AD_TAG (register with @MTProxybot first, see docs/SETUP.md)."
    USE_MIDDLE_PROXY="true"
else
    USE_MIDDLE_PROXY="false"
fi

# --- TLS domain ------------------------------------------------------------
TLS_DOMAIN="${TLS_DOMAIN:-www.microsoft.com}"
valid_hostname "$TLS_DOMAIN" || die "TLS_DOMAIN '$TLS_DOMAIN' is not a valid domain name."
case "$TLS_DOMAIN" in
    *.*) : ;;
    *) die "TLS_DOMAIN '$TLS_DOMAIN' must be a domain name containing a dot." ;;
esac

# --- Extra TLS domains (tls_domains) ---------------------------------------
# TLS_DOMAINS is a comma list of ADDITIONAL SNI domains served next to
# TLS_DOMAIN. Telemt merges them into [censorship] tls_domains with the
# primary first. Rotation softener: before changing TLS_DOMAIN, put the
# OLD domain here — old ee links then keep authenticating (Telemt's own
# documented advice). Normalized back into TLS_DOMAINS (deduplicated,
# primary removed) so panel.py sees exactly what was configured.
TLS_DOMAINS="${TLS_DOMAINS:-}"
_tls_extras=""
if [ -n "$TLS_DOMAINS" ]; then
    _old_ifs="$IFS"; IFS=','
    for _d in $TLS_DOMAINS; do
        IFS="$_old_ifs"
        # trim surrounding spaces
        _d="$(printf '%s' "$_d" | sed 's/^ *//; s/ *$//')"
        if [ -n "$_d" ]; then
            valid_hostname "$_d" || die "TLS_DOMAINS entry '$_d' is not a valid domain name."
            case "$_d" in
                *.*) : ;;
                *) die "TLS_DOMAINS entry '$_d' must be a domain name containing a dot." ;;
            esac
            if [ "$_d" != "$TLS_DOMAIN" ]; then
                case ",$_tls_extras," in
                    *",$_d,"*) : ;;
                    *) _tls_extras="${_tls_extras:+$_tls_extras,}$_d" ;;
                esac
            fi
        fi
        IFS=','
    done
    IFS="$_old_ifs"
    unset _old_ifs _d
fi
TLS_DOMAINS="$_tls_extras"
unset _tls_extras

# --- Ports -----------------------------------------------------------------
MTPROXY_PORT="${MTPROXY_PORT:-3128}"
check_port MTPROXY_PORT "$MTPROXY_PORT"
PANEL_PORT="${PANEL_PORT:-${PORT:-}}"
if [ -n "$PANEL_PORT" ]; then
    check_port PANEL_PORT "$PANEL_PORT"
fi
PUBLIC_HOST="${PUBLIC_HOST:-}"
if [ -n "$PUBLIC_HOST" ]; then
    valid_hostname "$PUBLIC_HOST" || die "PUBLIC_HOST '$PUBLIC_HOST' is not a valid hostname or IPv4 address."
fi
PUBLIC_PORT="${PUBLIC_PORT:-}"
if [ -n "$PUBLIC_PORT" ]; then
    check_port PUBLIC_PORT "$PUBLIC_PORT"
fi
TELEMT_API_PORT="${TELEMT_API_PORT:-9277}"
check_port TELEMT_API_PORT "$TELEMT_API_PORT"
UNKNOWN_SNI_MASK="${UNKNOWN_SNI_MASK:-false}"

# --- Control API token -----------------------------------------------------
# Optional Bearer token for [server.api]. It lands inside a quoted TOML
# string as part of auth_header, so restrict it to the Bearer-safe
# alphabet (this also keeps quotes/newlines out of the config).
TELEMT_API_TOKEN="${TELEMT_API_TOKEN:-}"
if [ -n "$TELEMT_API_TOKEN" ]; then
    case "$TELEMT_API_TOKEN" in
        *[!A-Za-z0-9._~+/=-]*) die "TELEMT_API_TOKEN contains characters outside the Bearer-safe set (A-Z a-z 0-9 . _ ~ + / = -)." ;;
    esac
    [ "${#TELEMT_API_TOKEN}" -le 256 ] || die "TELEMT_API_TOKEN is too long (max 256 chars)."
fi

# Panel-only display value (support handle shown on the landing page
# and the printable QR sheet); validated by panel.py, passed through.
SUPPORT_HANDLE="${SUPPORT_HANDLE:-}"

# --- WEB lane --------------------------------------------------------------
WEB_ENABLED="${WEB_ENABLED:-false}"
WEB_FQDN="${WEB_FQDN:-}"
WEB_PORT="${WEB_PORT:-18080}"
WEB_PUBLIC_IP="${WEB_PUBLIC_IP:-}"
check_port WEB_PORT "$WEB_PORT"
if is_true "$WEB_ENABLED"; then
    [ -n "$WEB_FQDN" ] || die "WEB_ENABLED=true requires WEB_FQDN (the Cloudflare Worker hostname)."
    valid_hostname "$WEB_FQDN" || die "WEB_FQDN must be a bare hostname, no scheme/port/path."
    case "$WEB_FQDN" in
        *.*) : ;;
        *) die "WEB_FQDN '$WEB_FQDN' must be a fully qualified domain name containing a dot." ;;
    esac
    if [ -z "$WEB_PUBLIC_IP" ]; then
        # Telemt requires public_addr to be the concrete public IP of the
        # WEB endpoint. Behind Cloudflare this is an anycast IP of the FQDN.
        # ahostsv4: only IPv4 answers are acceptable here; a plain
        # `getent hosts` may return an AAAA record first on dual-stack
        # names and the IPv4 check below would then abort a valid setup.
        WEB_PUBLIC_IP="$(getent ahostsv4 "$WEB_FQDN" | awk 'NR==1 {print $1}')"
        [ -n "$WEB_PUBLIC_IP" ] || die "Could not resolve WEB_FQDN '$WEB_FQDN'. Set WEB_PUBLIC_IP explicitly."
        log "WEB_PUBLIC_IP resolved from DNS: $WEB_PUBLIC_IP"
    fi
    case "$WEB_PUBLIC_IP" in
        *[!0-9.]*) die "WEB_PUBLIC_IP must be an IPv4 address (IPv6 public_addr is not supported by this kit)." ;;
    esac
fi

# --- Generate telemt.toml --------------------------------------------------
{
    cat <<EOF
# Generated by MeowStable entrypoint.sh from environment variables.
# Do not edit by hand; change the variables and restart. Schema reference:
# https://github.com/telemt/telemt/blob/main/docs/Config_params/CONFIG_PARAMS.en.md
show_link = "*"

[general]
use_middle_proxy = $USE_MIDDLE_PROXY
EOF
    if [ -n "$AD_TAG" ]; then
        printf 'ad_tag = "%s"\n' "$AD_TAG"
    fi
    cat <<EOF

[general.modes]
classic = true
secure = true
tls = true
EOF
    if [ -n "$PUBLIC_HOST" ]; then
        printf '\n[general.links]\npublic_host = "%s"\n' "$PUBLIC_HOST"
        [ -n "$PUBLIC_PORT" ] && printf 'public_port = %s\n' "$PUBLIC_PORT"
    fi
    cat <<EOF

[server]
port = $MTPROXY_PORT
listen_addr_ipv4 = "0.0.0.0"

[server.api]
enabled = true
listen = "127.0.0.1:$TELEMT_API_PORT"
whitelist = ["127.0.0.1/32", "::1/128"]
EOF
    # NOTE: read_only is deliberately NOT set. panel.py hot-applies
    # saved settings via POST /v1/system/reload, which is a write; the
    # API's protection is the loopback bind + loopback whitelist above
    # plus this optional Bearer token (auth_header).
    if [ -n "$TELEMT_API_TOKEN" ]; then
        printf 'auth_header = "Bearer %s"\n' "$TELEMT_API_TOKEN"
    fi
    cat <<EOF

[censorship]
tls_domain = "$TLS_DOMAIN"
EOF
    if [ -n "$TLS_DOMAINS" ]; then
        # tls_domains: primary first, then the extras — Telemt serves
        # ee links for every listed domain at once.
        _toml_list="\"$TLS_DOMAIN\""
        _old_ifs="$IFS"; IFS=','
        for _d in $TLS_DOMAINS; do
            _toml_list="$_toml_list, \"$_d\""
        done
        IFS="$_old_ifs"
        printf 'tls_domains = [%s]\n' "$_toml_list"
        unset _toml_list _old_ifs _d
    fi
    if is_true "$UNKNOWN_SNI_MASK"; then
        printf 'unknown_sni_action = "mask"\n'
    fi
    cat <<EOF

[access.users]
user = "$USER_SECRET"
EOF
    if [ -n "$EXTRA_USER_LINES" ]; then
        printf '%s\n' "$EXTRA_USER_LINES"
    fi
    # Panel-managed users (v5): secrets join [access.users]; their
    # limits land in the [access] maps Telemt 3.5.17 documents
    # (user_enabled / user_data_quota / user_quota_periods /
    # user_expirations / user_max_tcp_conns / user_max_unique_ips /
    # user_ad_tags / user_rate_limits).
    if [ -n "$PANEL_USER_LINES" ]; then
        printf '%s\n' "$PANEL_USER_LINES"
    fi
    if [ -n "$PANEL_USER_DISABLED_LINES" ]; then
        printf '\n[access.user_enabled]\n%s\n' "$PANEL_USER_DISABLED_LINES"
    fi
    if [ -n "$PANEL_USER_QUOTA_LINES" ]; then
        printf '\n[access.user_data_quota]\n%s\n' "$PANEL_USER_QUOTA_LINES"
    fi
    if [ -n "$PANEL_USER_PERIOD_LINES" ]; then
        printf '\n[access.user_quota_periods]\n%s\n' "$PANEL_USER_PERIOD_LINES"
    fi
    if [ -n "$PANEL_USER_EXPIRY_LINES" ]; then
        printf '\n[access.user_expirations]\n%s\n' "$PANEL_USER_EXPIRY_LINES"
    fi
    if [ -n "$PANEL_USER_CONNS_LINES" ]; then
        printf '\n[access.user_max_tcp_conns]\n%s\n' "$PANEL_USER_CONNS_LINES"
    fi
    if [ -n "$PANEL_USER_IPS_LINES" ]; then
        printf '\n[access.user_max_unique_ips]\n%s\n' "$PANEL_USER_IPS_LINES"
    fi
    if [ -n "$PANEL_USER_ADTAG_LINES" ]; then
        printf '\n[access.user_ad_tags]\n%s\n' "$PANEL_USER_ADTAG_LINES"
    fi
    if [ -n "$PANEL_USER_RATE_LINES" ]; then
        printf '\n[access.user_rate_limits]\n%s\n' "$PANEL_USER_RATE_LINES"
    fi
    if is_true "$WEB_ENABLED"; then
        cat <<EOF

[[server.listeners]]
ip = "127.0.0.1"
port = $WEB_PORT
transport = "web"
proxy_protocol = false
web_client_ip_source = "x_forwarded_for"
web_trusted_proxy_cidrs = ["127.0.0.1/32"]

[web]
enabled = true
carrier = "https"

[[web.vhosts]]
host = "$WEB_FQDN"
public_addr = "$WEB_PUBLIC_IP:443"

[web.vhosts.decoy]
mode = "http_upstream"
upstream = "http://127.0.0.1:18081"

[[web.vhosts.profiles]]
user = "user"
secret_mode = "dd"
EOF
    fi
} > "$CONFIG_PATH"
chmod 600 "$CONFIG_PATH"
log "Config written to $CONFIG_PATH"

# --- Print client links ----------------------------------------------------
hex_domain="$(printf '%s' "$TLS_DOMAIN" | od -A n -t x1 | tr -d ' \n')"
display_host="${PUBLIC_HOST:-<PUBLIC_HOST>}"
display_port="${PUBLIC_PORT:-<PUBLIC_PORT>}"
ee_value="ee${USER_SECRET}${hex_domain}"
dd_value="dd${USER_SECRET}"
log "=================================================================="
log "Client links (host/port are placeholders until PUBLIC_HOST/PUBLIC_PORT are set):"
printf '[meowstable]   ee (FakeTLS): tg://proxy?server=%s&port=%s&secret=%s\n' "$display_host" "$display_port" "$ee_value"
printf '[meowstable]   dd (secure) : tg://proxy?server=%s&port=%s&secret=%s\n' "$display_host" "$display_port" "$dd_value"
if [ -n "$TLS_DOMAINS" ]; then
    _old_ifs="$IFS"; IFS=','
    for _d in $TLS_DOMAINS; do
        IFS="$_old_ifs"
        _hex="$(printf '%s' "$_d" | od -A n -t x1 | tr -d ' \n')"
        printf '[meowstable]   ee (%s): tg://proxy?server=%s&port=%s&secret=ee%s%s\n' "$_d" "$display_host" "$display_port" "$USER_SECRET" "$_hex"
        IFS=','
    done
    IFS="$_old_ifs"
    unset _old_ifs _d _hex
fi
if [ -n "$EXTRA_USER_LINES" ]; then
    printf '%s\n' "$EXTRA_USER_LINES" | while IFS= read -r _line; do
        [ -n "$_line" ] || continue
        _n="${_line%% =*}"
        _s="$(printf '%s' "$_line" | sed 's/^[^"]*"\([^"]*\)".*/\1/')"
        printf '[meowstable]   ee [%s]: tg://proxy?server=%s&port=%s&secret=ee%s%s\n' "$_n" "$display_host" "$display_port" "$_s" "$hex_domain"
        printf '[meowstable]   dd [%s]: tg://proxy?server=%s&port=%s&secret=dd%s\n' "$_n" "$display_host" "$display_port" "$_s"
    done
fi
if is_true "$WEB_ENABLED"; then
    printf '[meowstable]   WEB         : tg://webproxy?server=%s&secret=%s\n' "$WEB_FQDN" "$dd_value"
    log "Telemt also prints the authoritative WEB link at startup; prefer it."
fi
log "=================================================================="

if [ "${MEOWSTABLE_GENERATE_ONLY:-}" = "1" ]; then
    log "Generate-only mode: exiting before download/start."
    exit 0
fi

# --- Panel / health server -------------------------------------------------
# Started BEFORE the Telemt download so /health answers during the
# download too; a slow or blocked GitHub download must not leave the
# service without a health endpoint for Railway's whole check window.
PANEL_PID=""
if [ -n "$PANEL_PORT" ]; then
    PANEL_PORT="$PANEL_PORT" WEB_RELAY_PORT="$WEB_PORT" WEB_ENABLED="$WEB_ENABLED" \
    WEB_FQDN="$WEB_FQDN" DECOY_DIR="/app/decoy" \
    USER_SECRET="$USER_SECRET" PUBLIC_HOST="$PUBLIC_HOST" PUBLIC_PORT="$PUBLIC_PORT" \
    RAILWAY_TCP_PROXY_DOMAIN="${RAILWAY_TCP_PROXY_DOMAIN:-}" \
    RAILWAY_TCP_PROXY_PORT="${RAILWAY_TCP_PROXY_PORT:-}" \
    TLS_DOMAIN="$TLS_DOMAIN" TLS_DOMAINS="$TLS_DOMAINS" AD_TAG="$AD_TAG" \
    SPONSOR_ENABLED="$SPONSOR_ENABLED" EXTRA_SECRETS="${EXTRA_SECRETS:-}" \
    SUPPORT_HANDLE="$SUPPORT_HANDLE" \
    MTPROXY_PORT="$MTPROXY_PORT" DATA_DIR="$DATA_DIR" \
    PANEL_USERS_FILE="$PANEL_USERS_FILE" \
    TELEMT_API_PORT="$TELEMT_API_PORT" TELEMT_API_TOKEN="$TELEMT_API_TOKEN" \
    UNKNOWN_SNI_MASK="$UNKNOWN_SNI_MASK" \
    PANEL_PASSWORD="${PANEL_PASSWORD:-}" PANEL_SETTINGS_FILE="$PANEL_SETTINGS_FILE" \
    TELEMT_VERSION="$TELEMT_VERSION" \
    python3 /app/panel.py &
    PANEL_PID=$!
    log "Panel/health server on port $PANEL_PORT (WEB relay -> 127.0.0.1:$WEB_PORT)"
fi

# --- Download Telemt (pinned, verified) ------------------------------------
arch="$(uname -m)"
case "$arch" in
    x86_64|amd64) TELEMT_ARCH="x86_64" ;;
    aarch64|arm64) TELEMT_ARCH="aarch64" ;;
    *) die "Unsupported architecture: $arch" ;;
esac
if [ -e /lib/ld-musl-x86_64.so.1 ] || [ -e /lib/ld-musl-aarch64.so.1 ]; then
    TELEMT_LIBC="musl"
else
    TELEMT_LIBC="gnu"
fi
ASSET="telemt-${TELEMT_ARCH}-linux-${TELEMT_LIBC}.tar.gz"
URL="https://github.com/telemt/telemt/releases/download/${TELEMT_VERSION}/${ASSET}"

# Select the built-in pin for this exact asset (an explicit
# TELEMT_SHA256 from the environment always wins).
if [ -z "$TELEMT_SHA256" ]; then
    case "$ASSET" in
        telemt-x86_64-linux-gnu.tar.gz)   TELEMT_SHA256="$TELEMT_SHA256_X86_64_GNU" ;;
        telemt-x86_64-linux-musl.tar.gz)  TELEMT_SHA256="$TELEMT_SHA256_X86_64_MUSL" ;;
        telemt-aarch64-linux-gnu.tar.gz)  TELEMT_SHA256="$TELEMT_SHA256_AARCH64_GNU" ;;
        telemt-aarch64-linux-musl.tar.gz) TELEMT_SHA256="$TELEMT_SHA256_AARCH64_MUSL" ;;
    esac
fi

# Binary cache on the data volume (audit missing-feature #1): the
# install dir lives in the ephemeral container layer, so without this
# every restart re-downloads the engine — and a slow/blocked GitHub
# turns a routine restart into a long outage (see B4/B5). The cache
# is keyed by version+arch+libc; only a binary that passed the same
# verification as a fresh download is ever stored here.
CACHE_BIN="$DATA_DIR/bin/telemt-${TELEMT_VERSION}-${TELEMT_ARCH}-${TELEMT_LIBC}"
if [ ! -x "$BIN_DIR/telemt" ] && [ -x "$CACHE_BIN" ]; then
    install -m 0755 "$CACHE_BIN" "$BIN_DIR/telemt"
    log "Telemt $TELEMT_VERSION restored from the data-volume cache (no download)."
fi

if [ ! -x "$BIN_DIR/telemt" ]; then
    log "Downloading Telemt $TELEMT_VERSION ($ASSET)"
    tmp="$(mktemp -d)"
    # B5: --retry does not cover a connection that stalls mid-transfer;
    # bound both the connect phase and the whole transfer so a hung
    # download fails (and the platform restarts us) instead of wedging
    # the boot forever with /health green but no engine.
    curl -fsSL --connect-timeout 15 --max-time 600 --retry 3 -o "$tmp/$ASSET" "$URL" || die "Download failed: $URL"
    if [ -n "$TELEMT_SHA256" ]; then
        (cd "$tmp" && printf '%s  %s\n' "$TELEMT_SHA256" "$ASSET" | sha256sum -c -) \
            || die "sha256 mismatch for $ASSET — refusing to run an unverified binary."
        log "sha256 verified."
    else
        log "WARNING: no TELEMT_SHA256 pin exists for asset $ASSET; skipping checksum verification."
        log "Downloaded tarball sha256 (pin this in entrypoint.sh): $(sha256sum "$tmp/$ASSET" | awk '{print $1}')"
    fi
    tar -xzf "$tmp/$ASSET" -C "$tmp"
    found="$(find "$tmp" -type f -name telemt | head -n 1)"
    [ -n "$found" ] || die "Binary 'telemt' not found inside $ASSET."
    install -m 0755 "$found" "$BIN_DIR/telemt"
    # Populate the volume cache for the next restart (best effort: a
    # failed cache write must never fail the boot).
    mkdir -p "$DATA_DIR/bin" 2>/dev/null || true
    if cp "$BIN_DIR/telemt" "$CACHE_BIN.tmp" 2>/dev/null; then
        mv "$CACHE_BIN.tmp" "$CACHE_BIN" 2>/dev/null || rm -f "$CACHE_BIN.tmp"
    else
        log "WARNING: could not cache the Telemt binary on the data volume."
    fi
    rm -rf "$tmp"
fi
log "Telemt binary: $("$BIN_DIR/telemt" --version 2>/dev/null || echo "version output unavailable")"

cd "$DATA_DIR"
if [ -n "$PANEL_PID" ]; then
    # Supervision (S2): the panel doubles as the engine's canary — it
    # exits non-zero when the Control API stays dead — so whichever of
    # the two processes dies first takes the service down with a
    # non-zero status and the platform (Railway) restarts everything.
    # Without a panel there is nothing to supervise with, and Telemt
    # simply replaces this shell via exec, exactly as before.
    "$BIN_DIR/telemt" "$CONFIG_PATH" &
    TELEMT_PID=$!
    _status=0
    wait -n "$TELEMT_PID" "$PANEL_PID" || _status=$?
    kill "$TELEMT_PID" "$PANEL_PID" 2>/dev/null || true
    wait "$TELEMT_PID" 2>/dev/null || true
    wait "$PANEL_PID" 2>/dev/null || true
    if [ "$_status" -eq 0 ]; then _status=1; fi
    log "A supervised process exited; shutting down with status $_status so the platform restarts the service."
    exit "$_status"
fi
exec "$BIN_DIR/telemt" "$CONFIG_PATH"
