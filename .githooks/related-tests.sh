#!/bin/sh
# related-tests — pure mapping from changed paths to related tests.
#
# stdin:  changed paths, one per line (the hook NUL-splits git output)
# stdout: selected existing tests/test_*.py paths, one per line, sorted
#         unique; or a single FULL line meaning "run the whole suite"
#         (fail-safe per openspec/changes/scope-precommit-tests design D1).
#
# Rules (in input order):
#   pyproject.toml      -> FULL   (holds the pytest configuration)
#   */__init__.py       -> FULL   (package import surface)
#   tests/test_*.py     -> selected directly, if the file still exists
#   tests/*.py          -> FULL   (conftest.py and shared helpers)
#   other *.py          -> key = directory basename, else the first
#                          underscore segment of the stem; select every
#                          test file whose name contains the key; no
#                          match -> FULL
#   src/* (non-.py)     -> FULL   (e.g. committed JSON schemas)
#   anything else       -> ignored (docs, charts, web, config)
set -eu

selected=""

# add_key <key>: select every existing test whose file name contains key.
# Returns 1 when the key matched nothing (caller decides the fallback).
add_key() {
    key=$1
    [ -n "$key" ] || return 1
    hits=0
    for t in tests/test_*.py; do
        [ -f "$t" ] || continue
        case "${t##*/}" in
            *"$key"*)
                selected="$selected$t
"
                hits=1
                ;;
        esac
    done
    [ "$hits" -eq 1 ]
}

# map_py <path>: resolve a changed .py file (outside tests/) to a key.
map_py() {
    sub=$(basename "$(dirname "$1")")
    stem=$(basename "$1" .py)
    first=${stem%%_*}
    if ! add_key "$sub"; then
        add_key "$first" || full=1
    fi
}

full=0
while IFS= read -r path; do
    [ -n "$path" ] || continue
    case "$path" in
        pyproject.toml)
            full=1
            ;;
        */__init__.py)
            full=1
            ;;
        tests/test_*.py)
            if [ -f "$path" ]; then
                selected="$selected$path
"
            fi
            ;;
        tests/*.py)
            full=1
            ;;
        *.py)
            [ "$full" -eq 1 ] || map_py "$path"
            ;;
        src/*)
            full=1
            ;;
        *)
            ;;
    esac
done

if [ "$full" -eq 1 ]; then
    printf 'FULL\n'
elif [ -n "$selected" ]; then
    printf '%s' "$selected" | sort -u
fi
