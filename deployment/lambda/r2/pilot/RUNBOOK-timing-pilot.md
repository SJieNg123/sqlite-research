# R2 計時 pilot：操作手冊

目的：在不碰 R2 的 4 個函式、handler、bundle 與 DB 的前提下，量 driver 迴圈每個點的牆鐘時間（`UpdateFunctionConfiguration`、waiter、冷啟動加 invoke），並同時驗證正式 batch 要用的整條流程：EC2、tmux、instance role。結果用 R2a〈Lambda 計時 batch 的時間估算〉登記的決定規則，決定用 1 個還是 4 個 driver。

- 測試函式：`r2-timing-pilot`。handler 是 `pilot/noop.py`，什麼都不做，只回傳是否為新環境與它收到的 point id。
- 每個記憶體大小（128 MB、256 MB）各 30 個點。每點的流程與 `driver.py run` 相同：換環境變數、waiter、invoke 一次。
- 只記錄 driver 端的三段牆鐘時間：`update_s`、`waiter_s`、`invoke_s`（含冷啟動）。不要求 log tail，不讀 REPORT。
- 下面的 `<EC2_ROLE>` 是 EC2 instance profile 的 role 名稱，`<ACCOUNT>` 只在你的 shell 裡展開，不寫進任何檔案。

## 1. CloudShell：建立測試函式（管理者權限）

```bash
cd <repo>/deployment/lambda/r2/pilot
zip -X -q noop.zip noop.py
aws iam create-role --role-name r2-timing-pilot-lambda \
  --assume-role-policy-document '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
aws iam attach-role-policy --role-name r2-timing-pilot-lambda \
  --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole
sleep 10   # 新 role 生效
aws lambda create-function --region ap-southeast-2 --function-name r2-timing-pilot \
  --runtime python3.12 --architectures x86_64 --handler noop.handler \
  --role "$(aws iam get-role --role-name r2-timing-pilot-lambda --query Role.Arn --output text)" \
  --zip-file fileb://noop.zip --memory-size 128 --timeout 300 --ephemeral-storage Size=512 \
  --environment 'Variables={PILOT_POINT=init}'
aws lambda wait function-active-v2 --region ap-southeast-2 --function-name r2-timing-pilot
aws lambda put-function-event-invoke-config --region ap-southeast-2 --function-name r2-timing-pilot \
  --maximum-retry-attempts 0
```

## 2. CloudShell：給 EC2 role 暫時權限（只開這個測試函式）

```bash
aws iam put-role-policy --role-name <EC2_ROLE> --policy-name r2-timing-pilot-temp \
  --policy-document file://pilot-ec2-policy.json
```

## 3. EC2（ap-southeast-2）：在 tmux 裡跑 pilot

```bash
tmux new -s r2pilot
aws sts get-caller-identity          # 應該顯示 instance role 的 assumed-role，不是任何使用者
cd <repo>                            # 與本機同一個 commit
python3 -m venv ~/r2venv && . ~/r2venv/bin/activate && pip install -q boto3
python3 -c 'import sys, boto3, botocore; print(sys.version.split()[0], boto3.__version__, botocore.__version__)' | tee pilot_env.txt
AWS_DEFAULT_REGION=ap-southeast-2 python3 deployment/lambda/r2/pilot/timing_pilot.py run \
  --function r2-timing-pilot --points 30 --out pilot.jsonl
```

- 跑到一半按 `Ctrl-b d` 離開 tmux，再 `tmux attach -t r2pilot` 接回，確認它還在跑。這一步是在驗證 tmux。
- 中斷後用同一個指令續跑，已有的點不重跑。
- 跑完把 `pilot.jsonl` 與 `pilot_env.txt` 傳回本機，並記下 EC2 的 instance type 與 AMI。

## 4. 本機：套用決定規則

```bash
python3 -I deployment/lambda/r2/pilot/timing_pilot.py estimate pilot.jsonl
```

輸出每個記憶體大小「update 加 waiter」的 p90、每點 10 s 的 init 上界（AWS on-demand init 的硬性上限）、提前量與 invoke 上界的合計、整批小時數，與決定（`one driver` 或 `four drivers, one per function`）。init 上界一項就有 75.0 h，所以決定必定是 4 個 driver，pilot 量出的是每個 driver 要跑多久。只有新環境、point id 相符、沒有 function error、沒有重試的點才計入。

## 5. CloudShell：刪除測試函式與暫時權限

```bash
aws iam delete-role-policy --role-name <EC2_ROLE> --policy-name r2-timing-pilot-temp
aws lambda delete-function --region ap-southeast-2 --function-name r2-timing-pilot
aws logs delete-log-group --region ap-southeast-2 --log-group-name /aws/lambda/r2-timing-pilot
aws iam detach-role-policy --role-name r2-timing-pilot-lambda \
  --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole
aws iam delete-role --role-name r2-timing-pilot-lambda
aws iam get-role-policy --role-name <EC2_ROLE> --policy-name r2-timing-pilot-temp 2>&1 | grep -q NoSuchEntity && echo "temp policy gone"
```

費用：60 次 invoke 與約 60 次設定更新，都在免費額度內；EC2 以實際執行的時數計。
