#!/usr/bin/env bash
# R2 on AWS Lambda. Run in AWS CloudShell next to the zip that build.sh wrote.
#
#   ./deploy.sh fsdiag     create <prefix>-fsdiag-m<mem> for each MEMS from fsdiag.zip,
#                          invoke each once, save fsdiag_m<mem>.json. Reads no latency:
#                          the invoke asks for no log tail, so no REPORT line is fetched.
#   ./deploy.sh functions  create or update <prefix>-<storage>-m<mem> from r2.zip
#   ./deploy.sh run SCHEDULE.json OUT.jsonl
#                          run a schedule written by driver.py schedule (timed; needs r2.zip)
#   ./deploy.sh teardown   delete every <prefix>-* function, the role and the bucket.
#                          Log groups are kept.
#
# PREFIX names one batch (default r2). MEMS defaults to "128 256".
set -euo pipefail
cd "$(dirname "$0")"
CMD="${1:-}"
case "$CMD" in fsdiag|functions|run|teardown) ;; *)
  echo "usage: $0 fsdiag|functions|run SCHEDULE OUT|teardown"; exit 2 ;; esac

PREFIX="${PREFIX:-r2}"
MEMS="${MEMS:-128 256}"
STORAGES="${STORAGES:-package tmp}"
LROLE="$PREFIX-lambda"
BASIC=arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole
export AWS_PAGER=""
REGION="${AWS_REGION:-$(aws configure get region || true)}"
[ -n "$REGION" ] || { echo "no AWS region: set AWS_REGION"; exit 1; }
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
BUCKET="$PREFIX-$ACCOUNT-$REGION"

retry() {
  local n
  for n in 1 2 3 4 5 6 7 8; do "$@" && return 0; echo "   not ready, retry in 10 s ($n/8)" >&2; sleep 10; done
  return 1
}

setup() {  # <zip>  -> uploads it, prints the role ARN
  aws s3api head-bucket --bucket "$BUCKET" >/dev/null 2>&1 || {
    if [ "$REGION" = us-east-1 ]; then aws s3api create-bucket --bucket "$BUCKET" >/dev/null
    else aws s3api create-bucket --bucket "$BUCKET" --create-bucket-configuration "LocationConstraint=$REGION" >/dev/null; fi; }
  aws s3 cp "$1" "s3://$BUCKET/$1" --only-show-errors
  aws iam get-role --role-name "$LROLE" >/dev/null 2>&1 || aws iam create-role --role-name "$LROLE" \
    --assume-role-policy-document '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}' >/dev/null
  aws iam attach-role-policy --role-name "$LROLE" --policy-arn "$BASIC"
  aws iam get-role --role-name "$LROLE" --query Role.Arn --output text
}

upsert() {  # <name> <zip> <handler> <memory> <timeout> <env-json>
  local fn=$1 zip=$2 h=$3 m=$4 t=$5 env=$6 role
  role=$(aws iam get-role --role-name "$LROLE" --query Role.Arn --output text)
  if aws lambda get-function --function-name "$fn" >/dev/null 2>&1; then
    aws lambda update-function-code --function-name "$fn" --s3-bucket "$BUCKET" --s3-key "$zip" >/dev/null
    aws lambda wait function-updated-v2 --function-name "$fn"
    aws lambda update-function-configuration --function-name "$fn" --handler "$h" --memory-size "$m" \
      --timeout "$t" --environment "$env" >/dev/null
  else
    retry aws lambda create-function --function-name "$fn" --runtime python3.12 --architectures x86_64 \
      --handler "$h" --role "$role" --code "S3Bucket=$BUCKET,S3Key=$zip" --memory-size "$m" \
      --timeout "$t" --environment "$env" >/dev/null
  fi
  aws lambda wait function-updated-v2 --function-name "$fn" 2>/dev/null || aws lambda wait function-active-v2 --function-name "$fn"
  # No retries: a retried invocation would land in the same, no longer fresh, environment.
  aws lambda put-function-event-invoke-config --function-name "$fn" --maximum-retry-attempts 0 >/dev/null
}

cmd_fsdiag() {
  [ -f fsdiag.zip ] || { echo "missing fsdiag.zip"; exit 1; }
  setup fsdiag.zip >/dev/null
  local m fn
  for m in $MEMS; do
    fn="$PREFIX-fsdiag-m$m"
    echo "== $fn"
    upsert "$fn" fsdiag.zip fsdiag.handler "$m" 300 'Variables={}'
    aws lambda invoke --function-name "$fn" --cli-read-timeout 310 "fsdiag_m$m.json" >/dev/null
    python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); e=d.get("environment",{}); print(json.dumps({k:e.get(k) for k in ("uname","package_fs","tmp_fs","mincore_var_task")}, indent=1)); print("controls usable:", d["var_task"]["controls"]["usable"], d["tmp_file"]["controls"]["usable"])' "fsdiag_m$m.json"
  done
  echo "== download fsdiag_m*.json with Actions -> Download file"
}

cmd_functions() {
  [ -f r2.zip ] || { echo "missing r2.zip (build.sh r2)"; exit 1; }
  setup r2.zip >/dev/null
  local m s
  for m in $MEMS; do for s in $STORAGES; do
    echo "== $PREFIX-$s-m$m"
    upsert "$PREFIX-$s-m$m" r2.zip handler.lambda_handler "$m" 60 'Variables={R2_POINT=none}'
  done; done
}

cmd_run() {
  [ $# -eq 2 ] || { echo "usage: $0 run SCHEDULE.json OUT.jsonl"; exit 2; }
  python3 driver.py run "$1" "$2" --bundle-sha256 "$(unzip -p r2.zip bundle.json | sha256sum | cut -d" " -f1)" \
    --code-sha256 "$(openssl dgst -sha256 -binary r2.zip | base64)"
}

cmd_teardown() {
  local fn
  for fn in $(aws lambda list-functions --query "Functions[?starts_with(FunctionName, '$PREFIX-')].FunctionName" --output text); do
    aws lambda delete-function --function-name "$fn"; echo "deleted function $fn"
  done
  aws iam detach-role-policy --role-name "$LROLE" --policy-arn "$BASIC" 2>/dev/null || true
  aws iam delete-role --role-name "$LROLE" 2>/dev/null || true
  aws s3 rb "s3://$BUCKET" --force 2>/dev/null || true
  echo "log groups /aws/lambda/$PREFIX-* are kept."
}

shift
"cmd_$CMD" "$@"
