#!/bin/sh
# Regenerate the hashed lock files for the Docker image (Python 3.13, musl).
#
#   scripts/lock.sh            refresh, keeping current pins where still valid
#   scripts/lock.sh --upgrade  move every dependency to its latest version
#   scripts/lock.sh --check    fail if a lock no longer matches its inputs
#
# x86_64 and aarch64 resolve identically, and each lock holds the hashes for all
# platforms, so one set of files serves both.
set -eu
cd "$(dirname "$0")/.."

compile() { # <input> <output> [extra uv args...]
    input=$1; output=$2; shift 2
    uv pip compile "$input" \
        --python-version 3.13 \
        --python-platform x86_64-unknown-linux-musl \
        --generate-hashes --no-header --quiet \
        --output-file "$output" "$@"
}

case "${1:-}" in
    --check)
        tmp=$(mktemp -d)
        trap 'rm -rf "$tmp"' EXIT
        status=0
        for pair in pyproject.toml:requirements.lock requirements-build.in:requirements-build.lock; do
            input=${pair%%:*}; lock=${pair##*:}
            cp "$lock" "$tmp/$lock"
            compile "$input" "$tmp/$lock"
            if ! diff -u "$lock" "$tmp/$lock"; then
                echo "$lock is out of date. Run scripts/lock.sh and commit it." >&2
                status=1
            fi
        done
        exit "$status"
        ;;
    --upgrade) extra=--upgrade ;;
    "") extra= ;;
    *) echo "usage: $0 [--check|--upgrade]" >&2; exit 2 ;;
esac

# shellcheck disable=SC2086  # $extra is empty or one flag
compile pyproject.toml requirements.lock $extra
# shellcheck disable=SC2086
compile requirements-build.in requirements-build.lock $extra
