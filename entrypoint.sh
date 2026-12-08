#!/usr/bin/env bash
# MeowStable entrypoint: validate env, generate telemt.toml, download the
# pinned Telemt binary, print the client links once, then run Telemt.
#
# Required/optional environment:
#   USER_SECRET      32 hex chars. If empty, one is generated and printed
#                    ONCE to the log. Set it explicitly for a stable link.
#   AD_TAG           32 hex chars from @MTProxybot (optional).
#   SPONSOR_ENABLED  "true" requires AD_TAG and enables use_middle_proxy.
#   TLS_DOMAIN       FakeTLS SNI domain (default: www.microsoft.com).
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
# PINNED UPSTREAM — bump these two lines to upgrade Telemt.
# TELEMT_SHA256 is the sha256 of the release tarball for YOUR architecture.
# Upstream (github.com/telemt/telemt) publishes no checksum file, so this
# ships empty: the download is then accepted with a loud warning. After a
# first trusted download, pin the printed sha256 here.
# ---------------------------------------------------------------------------
TELEMT_VERSION="3.5.17"
TELEMT_SHA256=""

BIN_DIR="/usr/local/bin"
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

# --- USER_SECRET -----------------------------------------------------------
USER_SECRET="${USER_SECRET:-}"
if [ -z "$USER_SECRET" ]; then
    USER_SECRET="$(od -A n -t x1 -N 16 /dev/urandom | tr -d ' \n')"
    log "=================================================================="
    log "USER_SECRET was not set. Generated one for this run ONLY:"
    log "  USER_SECRET=$USER_SECRET"
    log "Set USER_SECRET in the service variables, or every restart will"
    log "mint a new secret and break all distributed links."
    log "=================================================================="
fi
is_hex32 "$USER_SECRET" || die "USER_SECRET must be exactly 32 hex characters."
USER_SECRET="$(to_lower "$USER_SECRET")"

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
case "$TLS_DOMAIN" in
    *' '*|*'/'*|*'..'*|'') die "TLS_DOMAIN '$TLS_DOMAIN' is not a valid domain name." ;;
    *.*) : ;;
    *) die "TLS_DOMAIN '$TLS_DOMAIN' must be a domain name containing a dot." ;;
esac

# --- Ports -----------------------------------------------------------------
MTPROXY_PORT="${MTPROXY_PORT:-3128}"
case "$MTPROXY_PORT" in *[!0-9]*) die "MTPROXY_PORT must be a number." ;; esac
PANEL_PORT="${PANEL_PORT:-${PORT:-}}"
if [ -n "$PANEL_PORT" ]; then
    case "$PANEL_PORT" in *[!0-9]*) die "PANEL_PORT/PORT must be a number." ;; esac
fi
PUBLIC_HOST="${PUBLIC_HOST:-}"
PUBLIC_PORT="${PUBLIC_PORT:-}"
if [ -n "$PUBLIC_PORT" ]; then
    case "$PUBLIC_PORT" in *[!0-9]*) die "PUBLIC_PORT must be a number." ;; esac
fi

# --- WEB lane --------------------------------------------------------------
WEB_ENABLED="${WEB_ENABLED:-false}"
WEB_FQDN="${WEB_FQDN:-}"
WEB_PORT="${WEB_PORT:-18080}"
WEB_PUBLIC_IP="${WEB_PUBLIC_IP:-}"
case "$WEB_PORT" in *[!0-9]*) die "WEB_PORT must be a number." ;; esac
if is_true "$WEB_ENABLED"; then
    [ -n "$WEB_FQDN" ] || die "WEB_ENABLED=true requires WEB_FQDN (the Cloudflare Worker hostname)."
    case "$WEB_FQDN" in *' '*|*'/'*|*':'*) die "WEB_FQDN must be a bare hostname, no scheme/port/path." ;; esac
    if [ -z "$WEB_PUBLIC_IP" ]; then
        # Telemt requires public_addr to be the concrete public IP of the
        # WEB endpoint. Behind Cloudflare this is an anycast IP of the FQDN.
        WEB_PUBLIC_IP="$(getent hosts "$WEB_FQDN" | awk 'NR==1 {print $1}')"
        [ -n "$WEB_PUBLIC_IP" ] || die "Could not resolve WEB_FQDN '$WEB_FQDN'. Set WEB_PUBLIC_IP explicitly."
        log "WEB_PUBLIC_IP resolved from DNS: $WEB_PUBLIC_IP"
    fi
    case "$WEB_PUBLIC_IP" in
        *[!0-9.]*) die "WEB_PUBLIC_IP must be an IPv4 address (IPv6 public_addr is not supported by this kit)." ;;
    esac
fi

# --- Data dir --------------------------------------------------------------
DATA_DIR="${DATA_DIR:-/data}"
if ! mkdir -p "$DATA_DIR" 2>/dev/null || [ ! -w "$DATA_DIR" ]; then
    DATA_DIR="/app/data"
    mkdir -p "$DATA_DIR"
fi
CONFIG_PATH="$DATA_DIR/$CONFIG_NAME"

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

[censorship]
tls_domain = "$TLS_DOMAIN"

[access.users]
user = "$USER_SECRET"
EOF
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
if is_true "$WEB_ENABLED"; then
    printf '[meowstable]   WEB         : tg://webproxy?server=%s&secret=%s\n' "$WEB_FQDN" "$dd_value"
    log "Telemt also prints the authoritative WEB link at startup; prefer it."
fi
log "=================================================================="

if [ "${MEOWSTABLE_GENERATE_ONLY:-}" = "1" ]; then
    log "Generate-only mode: exiting before download/start."
    exit 0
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

if [ ! -x "$BIN_DIR/telemt" ]; then
    log "Downloading Telemt $TELEMT_VERSION ($ASSET)"
    tmp="$(mktemp -d)"
    curl -fsSL --retry 3 -o "$tmp/$ASSET" "$URL" || die "Download failed: $URL"
    if [ -n "$TELEMT_SHA256" ]; then
        (cd "$tmp" && printf '%s  %s\n' "$TELEMT_SHA256" "$ASSET" | sha256sum -c -) \
            || die "sha256 mismatch for $ASSET — refusing to run an unverified binary."
        log "sha256 verified."
    else
        log "WARNING: TELEMT_SHA256 is not pinned; skipping checksum verification."
        log "Downloaded tarball sha256 (pin this in entrypoint.sh): $(sha256sum "$tmp/$ASSET" | awk '{print $1}')"
    fi
    tar -xzf "$tmp/$ASSET" -C "$tmp"
    found="$(find "$tmp" -type f -name telemt | head -n 1)"
    [ -n "$found" ] || die "Binary 'telemt' not found inside $ASSET."
    install -m 0755 "$found" "$BIN_DIR/telemt"
    rm -rf "$tmp"
fi
log "Telemt binary: $("$BIN_DIR/telemt" --version 2>/dev/null || echo "version output unavailable")"

# --- Panel / health server -------------------------------------------------
if [ -n "$PANEL_PORT" ]; then
    PANEL_PORT="$PANEL_PORT" WEB_RELAY_PORT="$WEB_PORT" WEB_ENABLED="$WEB_ENABLED" \
    WEB_FQDN="$WEB_FQDN" DECOY_DIR="/app/decoy" python3 /app/panel.py &
    log "Panel/health server on port $PANEL_PORT (WEB relay -> 127.0.0.1:$WEB_PORT)"
fi

cd "$DATA_DIR"
exec "$BIN_DIR/telemt" "$CONFIG_PATH"
