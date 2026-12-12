#!/usr/bin/env bash
# Build an R2 Lambda package. Touches no AWS resource.
#
#   build.sh fsdiag   fsdiag.py + libr2deliver.so + test.db: the no-latency diagnostic
#   build.sh hintcap  hintcap.py + libr2deliver.so + test.db: pages one WILLNEED hint brings in,
#                     residency only (prereg/HC1.md, RUNBOOK-hintcap.md)
#   build.sh r2       the timed R2 handler. Refused unless HEAD holds a non-empty Lambda
#                     prediction under predictions/ (CLAUDE.md: Lambda is the held-out
#                     platform for #4) and a registered prereg/R2*.md, both unmodified
#                     in the working tree.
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
if [ "$KIND" = r2 ]; then
  preds=$(git -C "$ROOT" ls-tree -r --name-only HEAD -- predictions | grep -i lambda || true)
  [ -n "$preds" ] || refuse "HEAD has no Lambda prediction under predictions/ (Lambda is held out for #4)"
  for f in $preds; do [ "$(git -C "$ROOT" cat-file -s "HEAD:$f")" -gt 0 ] || refuse "$f is empty in HEAD"; done
  regs=$(git -C "$ROOT" ls-tree -r --name-only HEAD -- prereg | grep -E '^prereg/R2[^/]*\.md$' || true)
  [ -n "$regs" ] || refuse "HEAD has no prereg/R2*.md"
  for f in $regs; do git -C "$ROOT" show "HEAD:$f" | grep -q '未登記' && refuse "$f in HEAD is still marked 未登記"; done
  [ -z "$(git -C "$ROOT" status --porcelain -- predictions prereg)" ] || refuse "predictions/ or prereg/ differ from HEAD"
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
  grep -E '^[A-Z_]+=' "$HERE/lambda.conf" | sed 's/^/lambda      /'
  ( cd "$STAGE" && sha256sum -- * )
} > "$HERE/build/MANIFEST.$KIND.txt"
mv "$HERE/build/MANIFEST.$KIND.txt" "$STAGE/MANIFEST.txt"
chmod 644 "$STAGE"/*
( cd "$STAGE" && zip -q -X "$OUT" -- * )
[ "$KIND" != r2 ] || [ "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["db"]["sha256"])' "$STAGE/bundle.json")" = \
  "$(sha256sum "$STAGE/test.db" | cut -d' ' -f1)" ] || refuse "bundle db sha256 differs from the packaged test.db"
cp "$HERE/deploy.sh" "$HERE/lambda.conf" "$HERE/build/"
[ "$KIND" != r2 ] || cp "$HERE/driver.py" "$HERE/build/"

echo "wrote $OUT ($(( $(stat -c %s "$OUT") / 1048576 )) MB)"
echo "EXPECT_CODE_SHA256=$(openssl dgst -sha256 -binary "$OUT" | base64)"
sed 's/^/  /' "$STAGE/MANIFEST.txt"
[ -z "$dirty" ] || echo "  NOTE: built from uncommitted files. Commit first if the output will be cited."
