#!/usr/bin/env bash
# MeowStable local test suite. No network, no real secrets.
set -u
cd "$(dirname "$0")/.."
overall=0

run() {
    echo "== $1 =="
    if "$@"; then
        echo "-- PASS: $1"
    else
        echo "-- FAIL: $1"
        overall=1
    fi
    echo
}

run python3 tests/test_entrypoint.py
run python3 tests/test_landing.py
run python3 tests/test_watchdog.py
run python3 tests/test_panel.py
run python3 tests/test_round6.py
run python3 tests/test_v3.py
run python3 tests/test_v4.py
run python3 tests/test_v5.py
run bash tests/test_syntax.sh

if [ "$overall" -eq 0 ]; then
    echo "ALL TESTS PASS"
else
    echo "SOME TESTS FAILED"
fi
exit "$overall"
