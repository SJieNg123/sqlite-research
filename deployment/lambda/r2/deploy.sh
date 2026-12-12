#!/usr/bin/env bash
# R2 on AWS Lambda. Run in AWS CloudShell next to lambda.conf and the zip build.sh wrote.
#
#   EXPECT_CODE_SHA256=<from build.sh> ./deploy.sh fsdiag
#       create or update <prefix>-fsdiag-m<mem> for each MEMS from fsdiag.zip, check the
#       deployed CodeSha256 against the zip and against EXPECT_CODE_SHA256, check the
#       function settings against lambda.conf, then invoke each once and save
#       fsdiag_m<mem>.json. The invoke asks for no log tail: nothing reads a REPORT line.
#   PREFIX=hintcap EXPECT_CODE_SHA256=<from build.sh> ./deploy.sh hintcap
#       create hintcap-<storage>-m<mem> for each MEMS and package|tmp from hintcap.zip (refused if
#       any of them exists already, or if a hintcap_*.json is in this folder), run the same checks,
#       then invoke each once, in its first and so fresh environment, and save
#       hintcap_<storage>_m<mem>.json. No log tail. The records hold no time (prereg/HC1.md).
#   EXPECT_CODE_SHA256=<from build.sh> ./deploy.sh functions
#       the same checks for <prefix>-<storage>-m<mem> from r2.zip; invokes nothing
#   ./deploy.sh run SCHEDULE.json OUT.jsonl     the timed run (driver.py)
#   ./deploy.sh teardown
#       delete every <prefix>-* function, its CloudWatch log group (not downloaded,
#       not read), the role and the bucket, and write teardown_<utc>.txt
#
# PREFIX names one batch (default r2).
set -euo pipefail
cd "$(dirname "$0")"
CMD="${1:-}"
case "$CMD" in fsdiag|hintcap|functions|run|teardown) ;; *)
  echo "usage: $0 fsdiag|hintcap|functions|run SCHEDULE OUT|teardown"; exit 2 ;; esac
source ./lambda.conf
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION" AWS_PAGER=""

PREFIX="${PREFIX:-r2}"
STORAGES="${STORAGES:-package tmp}"
LROLE="$PREFIX-lambda"
BASIC=arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
BUCKET="$PREFIX-$ACCOUNT-$REGION"

retry() {
  local n
  for n in 1 2 3 4 5 6 7 8; do "$@" && return 0; echo "   not ready, retry in 10 s ($n/8)" >&2; sleep 10; done
  return 1
}

zip_sha() { openssl dgst -sha256 -binary "$1" | base64; }

setup() {  # <zip>
  aws s3api head-bucket --bucket "$BUCKET" >/dev/null 2>&1 ||
    aws s3api create-bucket --bucket "$BUCKET" --create-bucket-configuration "LocationConstraint=$REGION" >/dev/null
  aws s3 cp "$1" "s3://$BUCKET/$1" --only-show-errors
  aws iam get-role --role-name "$LROLE" >/dev/null 2>&1 || aws iam create-role --role-name "$LROLE" \
    --assume-role-policy-document '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}' >/dev/null
  aws iam attach-role-policy --role-name "$LROLE" --policy-arn "$BASIC"
}

upsert() {  # <name> <zip> <handler> <memory> <env>
  local fn=$1 zip=$2 h=$3 m=$4 env=$5 role
  role=$(aws iam get-role --role-name "$LROLE" --query Role.Arn --output text)
  if aws lambda get-function --function-name "$fn" >/dev/null 2>&1; then
    aws lambda update-function-code --function-name "$fn" --s3-bucket "$BUCKET" --s3-key "$zip" \
      --architectures "$ARCH" >/dev/null
    aws lambda wait function-updated-v2 --function-name "$fn"
    aws lambda update-function-configuration --function-name "$fn" --runtime "$RUNTIME" --handler "$h" \
      --memory-size "$m" --timeout "$TIMEOUT_S" --ephemeral-storage "Size=$EPHEMERAL_MB" \
      --environment "$env" >/dev/null
  else
    retry aws lambda create-function --function-name "$fn" --runtime "$RUNTIME" --architectures "$ARCH" \
      --handler "$h" --role "$role" --code "S3Bucket=$BUCKET,S3Key=$zip" --memory-size "$m" \
      --timeout "$TIMEOUT_S" --ephemeral-storage "Size=$EPHEMERAL_MB" --environment "$env" >/dev/null
    aws lambda wait function-active-v2 --function-name "$fn"
  fi
  aws lambda wait function-updated-v2 --function-name "$fn"
  # No retries: a retried invocation would land in the same, no longer fresh, environment.
  aws lambda put-function-event-invoke-config --function-name "$fn" --maximum-retry-attempts 0 >/dev/null
}

check() {  # <name> <zip> <memory>: refuse unless the deployed code and settings are the ones built
  local fn=$1 zip=$2 m=$3 local_sha deployed got want
  [ -n "${EXPECT_CODE_SHA256:-}" ] || { echo "set EXPECT_CODE_SHA256 to the value build.sh printed"; exit 1; }
  local_sha=$(zip_sha "$zip")
  deployed=$(aws lambda get-function-configuration --function-name "$fn" --query CodeSha256 --output text)
  echo "$fn CodeSha256 expected=$EXPECT_CODE_SHA256 zip=$local_sha deployed=$deployed" | tee -a "codesha_$PREFIX.txt"
  [ "$EXPECT_CODE_SHA256" = "$local_sha" ] && [ "$local_sha" = "$deployed" ] ||
    { echo "!!! $fn: CodeSha256 mismatch, refusing to invoke" | tee -a "codesha_$PREFIX.txt"; exit 1; }
  got=$(aws lambda get-function-configuration --function-name "$fn" \
        --query '[Runtime, Architectures[0], Timeout, MemorySize, EphemeralStorage.Size]' --output text | tr -s '\t' ' ')
  want="$RUNTIME $ARCH $TIMEOUT_S $m $EPHEMERAL_MB"
  echo "$fn settings $got" | tee -a "codesha_$PREFIX.txt"
  [ "$got" = "$want" ] || { echo "!!! $fn: settings are not lambda.conf ($want)"; exit 1; }
}

cmd_fsdiag() {
  [ -f fsdiag.zip ] || { echo "missing fsdiag.zip"; exit 1; }
  setup fsdiag.zip
  local m fn
  for m in $MEMS; do
    fn="$PREFIX-fsdiag-m$m"
    echo "== $fn"
    upsert "$fn" fsdiag.zip fsdiag.handler "$m" 'Variables={}'
    check "$fn" fsdiag.zip "$m"
    aws lambda invoke --function-name "$fn" --cli-read-timeout $((TIMEOUT_S + 30)) "fsdiag_m$m.json" >/dev/null
    python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print("  error:", d.get("errorMessage")) if "errorMessage" in d else print("  ok, keys:", sorted(d))' "fsdiag_m$m.json"
  done
  echo "== download fsdiag_m*.json and codesha_$PREFIX.txt (Actions -> Download file)"
}

cmd_hintcap() {
  [ "$PREFIX" = hintcap ] || { echo "run with PREFIX=hintcap"; exit 1; }
  [ -f hintcap.zip ] || { echo "missing hintcap.zip"; exit 1; }
  ! ls hintcap_*.json >/dev/null 2>&1 || { echo "hintcap_*.json already here: move them away first"; exit 1; }
  local m s fn
  for m in $MEMS; do for s in package tmp; do
    ! aws lambda get-function --function-name "$PREFIX-$s-m$m" >/dev/null 2>&1 ||
      { echo "!!! $PREFIX-$s-m$m exists: run teardown first, so each invocation is the function's first"; exit 1; }
  done; done
  setup hintcap.zip
  for m in $MEMS; do for s in package tmp; do
    fn="$PREFIX-$s-m$m"
    echo "== $fn"
    upsert "$fn" hintcap.zip hintcap.handler "$m" "Variables={HINTCAP_STORAGE=$s}"
    check "$fn" hintcap.zip "$m"
    aws lambda invoke --function-name "$fn" --cli-read-timeout $((TIMEOUT_S + 30)) "hintcap_${s}_m$m.json" >/dev/null
    python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); e=d.get("errorMessage") or d.get("error"); print("  error:", e) if e else print("  ok, invocation", d["invocation"], "controls usable", d["controls"]["usable"])' "hintcap_${s}_m$m.json"
  done; done
  echo "== next: PREFIX=hintcap ./deploy.sh teardown"
}

cmd_functions() {
  [ -f r2.zip ] || { echo "missing r2.zip (build.sh r2)"; exit 1; }
  setup r2.zip
  local m s
  for m in $MEMS; do for s in $STORAGES; do
    echo "== $PREFIX-$s-m$m"
    upsert "$PREFIX-$s-m$m" r2.zip handler.lambda_handler "$m" 'Variables={R2_POINT=none}'
    check "$PREFIX-$s-m$m" r2.zip "$m"
  done; done
}

cmd_run() {
  [ $# -eq 2 ] || { echo "usage: $0 run SCHEDULE.json OUT.jsonl"; exit 2; }
  python3 driver.py run "$1" "$2" --bundle-sha256 "$(unzip -p r2.zip bundle.json | sha256sum | cut -d' ' -f1)" \
    --code-sha256 "$(zip_sha r2.zip)"
}

cmd_teardown() {
  local fn lg out
  out="teardown_$(date -u +%Y%m%dT%H%M%SZ).txt"
  echo "teardown PREFIX=$PREFIX region=$REGION account=$ACCOUNT" | tee "$out"
  for fn in $(aws lambda list-functions --query "Functions[?starts_with(FunctionName, '$PREFIX-')].FunctionName" --output text); do
    aws lambda delete-function --function-name "$fn" && echo "deleted function $fn" | tee -a "$out"
  done
  for lg in $(aws logs describe-log-groups --log-group-name-prefix "/aws/lambda/$PREFIX-" \
                --query 'logGroups[].logGroupName' --output text); do
    aws logs delete-log-group --log-group-name "$lg" && echo "deleted log group $lg (not downloaded, not read)" | tee -a "$out"
  done
  aws iam detach-role-policy --role-name "$LROLE" --policy-arn "$BASIC" 2>/dev/null || true
  aws iam delete-role --role-name "$LROLE" 2>/dev/null && echo "deleted role $LROLE" | tee -a "$out" || true
  aws s3 rb "s3://$BUCKET" --force >/dev/null 2>&1 && echo "deleted bucket $BUCKET" | tee -a "$out" || true
  echo "left: $(aws logs describe-log-groups --log-group-name-prefix "/aws/lambda/$PREFIX-" --query 'length(logGroups)' --output text) log groups, $(aws lambda list-functions --query "length(Functions[?starts_with(FunctionName, '$PREFIX-')])" --output text) functions" | tee -a "$out"
}

shift
"cmd_$CMD" "$@"
