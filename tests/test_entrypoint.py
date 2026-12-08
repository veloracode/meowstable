#!/usr/bin/env python3
"""Entrypoint config-generation test.

Runs entrypoint.sh in MEOWSTABLE_GENERATE_ONLY mode with sample env in a
temp dir, parses the produced telemt.toml with tomllib, and asserts the
expected keys/values. Also checks that invalid env fails loudly.
"""
import os
import subprocess
import sys
import tempfile
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENTRYPOINT = os.path.join(ROOT, "entrypoint.sh")

SECRET = "00112233445566778899aabbccddeeff"
TAG = "ffeeddccbbaa99887766554433221100"

failures = []


def check(cond, label):
    print(("  ok  " if cond else " FAIL ") + label)
    if not cond:
        failures.append(label)


def run_entrypoint(env_extra):
    tmp = tempfile.mkdtemp()
    env = {
        "PATH": os.environ["PATH"],
        "DATA_DIR": tmp,
        "MEOWSTABLE_GENERATE_ONLY": "1",
    }
    env.update(env_extra)
    proc = subprocess.run(
        ["bash", ENTRYPOINT], env=env, capture_output=True, text=True, timeout=60
    )
    config_path = os.path.join(tmp, "telemt.toml")
    config = None
    if os.path.exists(config_path):
        with open(config_path, "rb") as fh:
            config = tomllib.load(fh)
    return proc, config


def main():
    print("test_entrypoint: full env (sponsor + WEB)")
    proc, cfg = run_entrypoint({
        "USER_SECRET": SECRET,
        "AD_TAG": TAG,
        "SPONSOR_ENABLED": "true",
        "PUBLIC_HOST": "example.proxy.rlwy.net",
        "PUBLIC_PORT": "44321",
        "WEB_ENABLED": "true",
        "WEB_FQDN": "proxy.example.com",
        "WEB_PUBLIC_IP": "203.0.113.10",
    })
    check(proc.returncode == 0, f"exit 0 (stderr: {proc.stderr.strip()[:200]})")
    check(cfg is not None, "telemt.toml produced and parses as TOML")
    if cfg:
        check(cfg["general"]["use_middle_proxy"] is True, "use_middle_proxy = true")
        check(cfg["general"]["ad_tag"] == TAG, "ad_tag written")
        modes = cfg["general"]["modes"]
        check(modes == {"classic": True, "secure": True, "tls": True},
              "modes classic/secure/tls all on")
        links = cfg["general"]["links"]
        check(links["public_host"] == "example.proxy.rlwy.net", "links.public_host")
        check(links["public_port"] == 44321, "links.public_port")
        check(cfg["server"]["port"] == 3128, "server.port = 3128")
        check(cfg["censorship"]["tls_domain"] == "www.microsoft.com",
              "default tls_domain is www.microsoft.com (not cloudflare)")
        check(cfg["access"]["users"]["user"] == SECRET, "access.users.user = secret")
        listener = cfg["server"]["listeners"][0]
        check(listener["transport"] == "web" and listener["port"] == 18080,
              "WEB listener on 127.0.0.1:18080")
        check(cfg["web"]["enabled"] is True and cfg["web"]["carrier"] == "https",
              "web enabled, carrier https")
        vhost = cfg["web"]["vhosts"][0]
        check(vhost["host"] == "proxy.example.com", "vhost host")
        check(vhost["public_addr"] == "203.0.113.10:443", "vhost public_addr")
        check(vhost["decoy"]["mode"] == "http_upstream", "vhost decoy mode")
        check(vhost["profiles"][0]["secret_mode"] == "dd", "vhost profile dd")

    print("test_entrypoint: minimal env (no sponsor, no WEB)")
    proc, cfg = run_entrypoint({"USER_SECRET": SECRET})
    check(proc.returncode == 0, "exit 0")
    if cfg:
        check(cfg["general"]["use_middle_proxy"] is False,
              "use_middle_proxy = false without sponsor")
        check("ad_tag" not in cfg["general"], "no ad_tag key without AD_TAG")
        check("web" not in cfg, "no [web] table without WEB_ENABLED")
        check("links" not in cfg["general"], "no [general.links] without PUBLIC_HOST")

    print("test_entrypoint: invalid env must fail loudly")
    proc, _ = run_entrypoint({"USER_SECRET": "xyz"})
    check(proc.returncode != 0 and "ERROR" in proc.stderr, "bad USER_SECRET rejected")
    proc, _ = run_entrypoint({"USER_SECRET": SECRET, "SPONSOR_ENABLED": "true"})
    check(proc.returncode != 0 and "AD_TAG" in proc.stderr,
          "SPONSOR_ENABLED without AD_TAG rejected")
    proc, _ = run_entrypoint({"USER_SECRET": SECRET, "TLS_DOMAIN": "nodot"})
    check(proc.returncode != 0, "TLS_DOMAIN without dot rejected")
    proc, _ = run_entrypoint({"USER_SECRET": SECRET, "WEB_ENABLED": "true"})
    check(proc.returncode != 0, "WEB_ENABLED without WEB_FQDN rejected")

    print("test_entrypoint: regression — TOML injection / port range")
    proc, _ = run_entrypoint({
        "USER_SECRET": SECRET,
        "PUBLIC_HOST": 'evil"\n[general]\nuse_middle_proxy = true\nx = "',
    })
    check(proc.returncode != 0, "PUBLIC_HOST with quote/newline rejected (TOML injection)")
    proc, _ = run_entrypoint({"USER_SECRET": SECRET, "TLS_DOMAIN": 'a.b"x'})
    check(proc.returncode != 0, "TLS_DOMAIN with quote rejected (TOML injection)")
    proc, _ = run_entrypoint({
        "USER_SECRET": SECRET, "WEB_ENABLED": "true",
        "WEB_FQDN": 'a.b"x', "WEB_PUBLIC_IP": "203.0.113.10",
    })
    check(proc.returncode != 0, "WEB_FQDN with quote rejected (TOML injection)")
    proc, _ = run_entrypoint({"USER_SECRET": SECRET, "MTPROXY_PORT": "99999"})
    check(proc.returncode != 0, "MTPROXY_PORT above 65535 rejected")
    proc, _ = run_entrypoint({
        "USER_SECRET": SECRET, "PUBLIC_HOST": "h.example.com",
        "PUBLIC_PORT": "70000",
    })
    check(proc.returncode != 0, "PUBLIC_PORT above 65535 rejected")

    if failures:
        print(f"test_entrypoint: {len(failures)} FAILURE(S)")
        return 1
    print("test_entrypoint: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
