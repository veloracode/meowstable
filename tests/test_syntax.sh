#!/usr/bin/env bash
# Syntax checks: worker.js via node (if present), entrypoint.sh via bash -n,
# python files via py_compile.
set -u
cd "$(dirname "$0")/.."
fail=0

if command -v node >/dev/null 2>&1; then
    # worker.js is an ES module; --check needs the module goal. Copy to
    # .mjs so node parses it as ESM.
    tmp="$(mktemp -d)"
    cp worker/worker.js "$tmp/worker.mjs"
    if node --check "$tmp/worker.mjs"; then
        echo "  ok   node --check worker/worker.js"
    else
        echo " FAIL node --check worker/worker.js"
        fail=1
    fi
    rm -rf "$tmp"
else
    echo "  skip node not installed — worker.js syntax NOT verified"
fi

for f in entrypoint.sh tests/run_all.sh; do
    if bash -n "$f"; then
        echo "  ok   bash -n $f"
    else
        echo " FAIL bash -n $f"
        fail=1
    fi
done

for f in panel.py landing/generate_landing.py watchdog/check.py; do
    if python3 -m py_compile "$f"; then
        echo "  ok   py_compile $f"
    else
        echo " FAIL py_compile $f"
        fail=1
    fi
done

# The generated example config must at least parse as TOML.
if python3 -c "import tomllib; tomllib.load(open('telemt.toml.example','rb'))" 2>/dev/null; then
    echo "  ok   telemt.toml.example parses as TOML"
else
    echo " FAIL telemt.toml.example does not parse as TOML"
    fail=1
fi

[ "$fail" -eq 0 ] && echo "test_syntax: PASS" || echo "test_syntax: FAIL"
exit "$fail"
