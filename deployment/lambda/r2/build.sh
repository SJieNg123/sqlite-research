#!/usr/bin/env bash
# Build an R2 Lambda package. Touches no AWS resource.
#
#   build.sh fsdiag   fsdiag.py + libr2deliver.so + test.db: the no-latency diagnostic
#   build.sh hintcap  hintcap.py + libr2deliver.so + test.db: pages one WILLNEED hint brings in,
#                     residency only (prereg/HC1.md, RUNBOOK-hintcap.md)
#   build.sh r2       the timed R2 handler. Refused unless build_gate.py passes: HEAD holds
#                     #4's Lambda predictions (predictions/heldout.json; CLAUDE.md: Lambda is
#                     the held-out platform for #4) and registered prereg/R2*.md naming one
#                     handler commit (R2_HANDLER_COMMIT=), and the handler files equal that
#                     commit byte for byte in the working tree; after staging, build_gate.py
#                     --stage checks the staged code, every bundle source and test.db against
#                     that commit.
#
# Writes build/<kind>.zip with a MANIFEST.txt (git commit, sha256 of every file).
set -euo pipefail
KIND="${1:-}"
case "$KIND" in fsdiag|hintcap|r2) ;; *) echo "usage: $0 fsdiag|hintcap|r2"; exit 2 ;; esac

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
OW="$ROOT/deployment/openwhisk/action"
STAGE="$HERE/build/$KIND"
OUT="$HERE/build/$KIND.zip"

refuse() { echo "refused: $*"; exit 1; }
PIN=""
if [ "$KIND" = r2 ]; then
  PIN=$(python3 -I "$HERE/build_gate.py" "$ROOT") || refuse "build_gate.py (reason above)"
fi

rm -rf "$STAGE" "$OUT"
mkdir -p "$STAGE"
cp "$ROOT/pipeline/preparation/layout_rewriter/runs/test.db" "$STAGE/"
gcc -O2 -shared -fPIC -fno-stack-protector -o "$STAGE/libr2deliver.so" "$HERE/deliver.c"
# python3.12 on Lambda runs on Amazon Linux 2023 (glibc 2.34); hintcap.py records the runtime's
# glibc. clock_gettime (GLIBC_2.17) came in with the C-timed hint loops in 1ba9084.
GLIBC_MAX=2.34
need=$(objdump -T "$STAGE/libr2deliver.so" | grep -o 'GLIBC_[0-9.]*' | sed 's/^GLIBC_//' | sort -uV | tail -1)
[ "$(printf '%s\n%s\n' "$need" "$GLIBC_MAX" | sort -V | tail -1)" = "$GLIBC_MAX" ] ||
  refuse "libr2deliver.so needs GLIBC_$need, newer than the runtime's $GLIBC_MAX"
if [ "$KIND" != r2 ]; then
  cp "$HERE/$KIND.py" "$STAGE/"
else
  cp "$HERE/handler.py" "$OW/sqlite_bridge.py" "$OW/oracle.py" "$OW/residency.py" "$STAGE/"
  python3 -I "$HERE/make_bundle.py" "$STAGE/bundle.json"
fi

dirty=$(git -C "$ROOT" status --porcelain -- deployment/lambda/r2 "$OW" | head -1)
{
  echo "kind        $KIND"
  echo "built_utc   $(date -u +%FT%TZ)"
  echo "git_head    $(git -C "$ROOT" rev-parse HEAD)${dirty:+ (uncommitted changes in deployment/lambda/r2 or the OpenWhisk action)}"
  [ -z "$PIN" ] || echo "pinned      $PIN (R2_HANDLER_COMMIT of the registered R2 preregs)"
  grep -E '^[A-Z_]+=' "$HERE/lambda.conf" | sed 's/^/lambda      /'
  ( cd "$STAGE" && sha256sum -- * )
} > "$HERE/build/MANIFEST.$KIND.txt"
mv "$HERE/build/MANIFEST.$KIND.txt" "$STAGE/MANIFEST.txt"
chmod 644 "$STAGE"/*
[ "$KIND" != r2 ] || python3 -I "$HERE/build_gate.py" "$ROOT" --stage "$STAGE" "$PIN" ||
  refuse "the staged package is not the pinned commit's (reason above)"
( cd "$STAGE" && zip -q -X "$OUT" -- * )
[ "$KIND" != r2 ] || [ "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["db"]["sha256"])' "$STAGE/bundle.json")" = \
  "$(sha256sum "$STAGE/test.db" | cut -d' ' -f1)" ] || refuse "bundle db sha256 differs from the packaged test.db"
cp "$HERE/deploy.sh" "$HERE/lambda.conf" "$HERE/build/"
[ "$KIND" != r2 ] || cp "$HERE/driver.py" "$HERE/lead_grid.json" "$HERE/build/"

echo "wrote $OUT ($(( $(stat -c %s "$OUT") / 1048576 )) MB)"
echo "EXPECT_CODE_SHA256=$(openssl dgst -sha256 -binary "$OUT" | base64)"
sed 's/^/  /' "$STAGE/MANIFEST.txt"
[ -z "$dirty" ] || echo "  NOTE: built from uncommitted files. Commit first if the output will be cited."
