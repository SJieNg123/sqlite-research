# R2 正式 batch：操作手冊

這份手冊跑的是已登記的 R2a 與 R2b（`prereg/R2a.md`、`prereg/R2b.md`，5b268f1）的 Lambda 計時 batch。整批是 13,500 對、27,000 個點，由單一 driver 在 EC2 上依序執行（R2a〈Lambda 計時 batch 的時間估算〉）。整批時間的上界是 82.1 h 加上 update 和 waiter 那一項，init 用的是 10 s 的硬性上限，實際應該短得多。

三台機器各做一部分：

| 機器 | 狀態 | 做什麼 |
|---|---|---|
| 工作站 | r2-lambda 的 worktree | 1. build；6. 收結果 |
| CloudShell（ap-southeast-2） | sparse checkout，只有 `deployment/lambda/r2`，commit 2d6cd98；家目錄只有 1 GB | 2. 收 r2.zip；3. 部署 4 個函式、開 EC2 權限；7. teardown |
| EC2（Amazon Linux 2023、t3.micro、instance profile `r2-driver-ec2`） | r2-lambda 的完整 clone，commit 2d6cd98；pilot 用過的 python3 venv 與 boto3 | 4. 產生排程、跑 driver；5. 續跑 |

下面的 `<…>` 是你在自己的 shell 裡填的值，不寫進任何會 commit 的檔案。`<CS_R2>` 是 CloudShell 上 sparse checkout 的 `deployment/lambda/r2` 目錄，`<EC2_REPO>` 是 EC2 上 clone 的根目錄。

## 0. 三台機器上的檔案必須相同

工作站、CloudShell 與 EC2 用的這五個檔案，都必須是 2d6cd98 的內容。每台機器在進入下面的步驟之前，先在 `deployment/lambda/r2` 目錄裡核對：

```bash
sha256sum -c - <<'EOF'
02bebfa910ff2820c14eb777b0bdbc5a24f2ff22245ebe25c38938b2cfca5438  deploy.sh
ae37aa056a89d0ea15a14851abec47ef4745d2efbb5bcced8066058a570570a2  lambda.conf
583f04c0fa3548a8d18525998628da71b8384ad3c4c9b71d13f1fbc3073f90b4  driver.py
bc90f64ff611706ba77723afda588c1e908d9b4162b6f6f8a72668531da6fb41  lead_grid.json
773ff2700f9d71df012f66f8a23dcdb4722ebc8ae6c2458c5b8e8714b3ed0e74  ec2-driver-policy.json
EOF
```

五行都要印 `OK`。工作站的 r2-lambda 比 2d6cd98 多了這份手冊，所以 build 出來的 `MANIFEST.txt` 的 `git_head` 是加入手冊的那個 commit。上面五個檔案、handler 與 bundle 的來源都沒有變，build_gate.py 也會核對 handler 與已登記的 `R2_HANDLER_COMMIT`（5bf0ec0）逐位元組相同。

**從步驟 1 到步驟 7 之間不要重新 build。** 每次 build 的 zip 都不同，CodeSha256 也不同。driver 遇到部署的 CodeSha256 與它拿到的值不同時會拒絕執行。如果非重新 build 不可，就從步驟 1 重來，並重新部署。

## 1. 工作站：build

```bash
cd /home/sjie/restored-u03/sqlite-r2-lambda
git status --short deployment/lambda/r2 deployment/openwhisk/action   # 必須沒有輸出
deployment/lambda/r2/build.sh r2
```

- build.sh 先跑 build_gate.py：HEAD 要有 Lambda 的預測與已登記的 `prereg/R2*.md`，而且 handler 檔案要等於 `R2_HANDLER_COMMIT`。不通過就拒絕，不產生 zip。
- 成功時印出 `wrote .../build/r2.zip`、`EXPECT_CODE_SHA256=...` 與 `MANIFEST.txt`。`MANIFEST.txt` 裡的 `git_head` 不能帶「uncommitted changes」的字樣。

把後面要用的兩個值寫進 build 目錄（build/ 不會被 commit）：

```bash
cd deployment/lambda/r2/build
CODE=$(openssl dgst -sha256 -binary r2.zip | base64)
BUNDLE=$(unzip -p r2.zip bundle.json | sha256sum | cut -d' ' -f1)
printf 'CODE_SHA256=%s\nBUNDLE_SHA256=%s\n' "$CODE" "$BUNDLE" | tee r2_hashes.txt
ls -l r2.zip
```

`CODE_SHA256` 必須等於 build.sh 印出的 `EXPECT_CODE_SHA256`。`BUNDLE_SHA256` 是 driver 送給 handler 的值。handler 會拿它和 package 裡的 bundle.json 比對，不同時該點記為錯誤。

## 2. 傳 r2.zip 到 CloudShell

1. CloudShell 右上角 Actions → Upload file，選工作站的 `deployment/lambda/r2/build/r2.zip`（大約 70 MB）。檔案會放在家目錄。
2. 在 CloudShell：

```bash
df -h ~                                  # 家目錄 1 GB，剩餘要大於 zip 的大小
mv ~/r2.zip <CS_R2>/
cd <CS_R2>
openssl dgst -sha256 -binary r2.zip | base64     # 必須等於 r2_hashes.txt 的 CODE_SHA256
```

接著做步驟 0 的核對。CloudShell 上不需要 build/ 目錄、driver 的執行環境或其他檔案：`deploy.sh functions` 只用 `deploy.sh`、`lambda.conf`、`r2.zip` 與 aws CLI。

## 3. CloudShell：部署 4 個函式，開 EC2 的權限

這一步會建立 AWS 資源並開始計費（S3 bucket、IAM role、4 個 Lambda 函式）。依 CLAUDE.md，執行前要先確認。

```bash
cd <CS_R2>
EXPECT_CODE_SHA256='<CODE_SHA256>' ./deploy.sh functions
```

- 它會建立或更新 `r2-package-m128`、`r2-package-m256`、`r2-tmp-m128`、`r2-tmp-m256`。每個函式都會核對部署的 CodeSha256 是否等於 zip 和 `EXPECT_CODE_SHA256`，以及設定是否等於 `lambda.conf`。只要有一個不符就停止。它不 invoke 任何函式。
- 輸出寫在 `codesha_r2.txt`，每個函式兩行。用 Actions → Download file 下載到工作站，步驟 6 會放進結果目錄。

給 EC2 的 instance role 加上 driver 的權限。這個權限只開這 4 個函式的 `GetFunctionConfiguration`、`GetFunction`、`UpdateFunctionConfiguration` 與 `InvokeFunction`：

```bash
EC2_ROLE=$(aws iam get-instance-profile --instance-profile-name r2-driver-ec2 \
  --query 'InstanceProfile.Roles[0].RoleName' --output text)
aws iam put-role-policy --role-name "$EC2_ROLE" --policy-name r2-driver \
  --policy-document file://ec2-driver-policy.json
aws iam list-role-policies --role-name "$EC2_ROLE"    # 應該有 r2-driver；不應該再有 pilot 的 r2-timing-pilot-temp
```

如果 `r2-timing-pilot-temp` 還在，先依 `pilot/RUNBOOK-timing-pilot.md` 第 5 步刪除 pilot 的函式和暫時權限。

## 4. EC2：產生排程，在 tmux 裡跑 driver

```bash
tmux new -s r2
aws sts get-caller-identity                  # 應該是 instance role 的 assumed-role
cd <EC2_REPO> && git log --oneline -1        # 2d6cd98
cd deployment/lambda/r2                      # 在這裡做步驟 0 的核對
. ~/r2venv/bin/activate
mkdir -p ~/r2run
```

記錄執行環境（R2a 規定寫進結果目錄的 `env.txt`）：

```bash
TOKEN=$(curl -s -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')
md() { curl -s -H "X-aws-ec2-metadata-token: $TOKEN" "http://169.254.169.254/latest/meta-data/$1"; }
{ echo "instance_type $(md instance-type)"; echo "ami $(md ami-id)"; echo "region $(md placement/region)"
  echo "os $(. /etc/os-release; echo "$PRETTY_NAME")"; echo "repo_head $(git -C <EC2_REPO> rev-parse HEAD)"
  python3 -c 'import sys, boto3, botocore; print("python", sys.version.split()[0]); print("boto3", boto3.__version__); print("botocore", botocore.__version__)'
} | tee ~/r2run/env.txt
```

產生排程。排程由 driver 裡寫死的參數與 `lead_grid.json` 算出，`run` 會再算一次，排程與已登記的不同時拒絕執行：

```bash
python3 driver.py schedule ~/r2run/schedule.json      # 印出 27000 points
```

開跑。兩個值來自工作站的 `r2_hashes.txt`：

```bash
AWS_DEFAULT_REGION=ap-southeast-2 python3 driver.py run ~/r2run/schedule.json ~/r2run/r2.jsonl \
  --bundle-sha256 '<BUNDLE_SHA256>' --code-sha256 '<CODE_SHA256>'
```

- 開始前，driver 會核對 4 個函式部署的 CodeSha256。只要有一個不是 `<CODE_SHA256>` 就停止，什麼都不跑。
- 每個點：寫入 `R2_POINT`、等 waiter、invoke 一次，然後在 `r2.jsonl` 寫一行並 flush。client 不重試。
- 按 `Ctrl-b d` 離開 tmux，driver 會繼續跑。之後用 `tmux attach -t r2` 接回。
- 看進度只數行數：`wc -l ~/r2run/r2.jsonl`。跑完之前不看任何延遲欄位，也不依資料決定提早停止。

## 5. 續跑

driver 停止的原因可能是 tmux 或 EC2 重開、網路錯誤，或某個 AWS 呼叫失敗。三種情況都用**同一個指令**續跑：

```bash
tmux new -A -s r2
cd <EC2_REPO>/deployment/lambda/r2 && . ~/r2venv/bin/activate
AWS_DEFAULT_REGION=ap-southeast-2 python3 driver.py run ~/r2run/schedule.json ~/r2run/r2.jsonl \
  --bundle-sha256 '<BUNDLE_SHA256>' --code-sha256 '<CODE_SHA256>'
```

- driver 讀出 `r2.jsonl` 裡已有的 point_id，跳過這些點，從下一個點接著跑。一對的兩點可能因此隔著中斷。R2a 規定照樣使用這些對，並回報隔著中斷的對數（從每一列的 `utc_start` 看得出來）。
- `r2.jsonl` 只能附加，不要手動修改或刪除任何一行。如果續跑在讀 `r2.jsonl` 時出現 JSON 錯誤（例如最後一行在寫到一半時被中斷），就停下來回報，不要自己修這個檔案。
- 不要換排程檔，也不要換那兩個 hash。函式被重新部署過的話，driver 會因為 CodeSha256 不符而拒絕執行。這時停下來回報。

跑完時 `wc -l ~/r2run/r2.jsonl` 應該是 27000。

## 6. 傳回結果

在工作站建立結果目錄（CLAUDE.md 的 `results/<date>-<git-sha>-<config-hash>/`）。`<YYYYMMDD>` 用正式 batch 開始那天的 UTC 日期：

```bash
cd /home/sjie/restored-u03/sqlite-r2-lambda
. deployment/lambda/r2/build/r2_hashes.txt
python3 -I deployment/lambda/r2/results_dir.py deployment/lambda/r2/build/r2.zip "$CODE_SHA256" <YYYYMMDD> --write
```

它會確認 zip 的 CodeSha256、確認 zip 不是由未 commit 的檔案 build 的，再建立目錄和 `config.txt`，並印出目錄名稱（下面寫成 `<RES>`）。這個目錄已經存在時，它會拒絕執行。

在 EC2 上先算 sha256：

```bash
cd ~/r2run && sha256sum schedule.json r2.jsonl env.txt <EC2_REPO>/pilot.jsonl <EC2_REPO>/pilot_env.txt
```

pilot 的兩個檔案放在 pilot 當時執行的目錄（`<EC2_REPO>`）。如果不在那裡，用 `find ~ -name pilot.jsonl` 找出來。

用你連到 EC2 的方式（SSH 的 `scp`，或 EC2 Instance Connect）把檔案複製到工作站：

| 檔案 | 來源 | 放到 |
|---|---|---|
| `schedule.json`、`r2.jsonl`、`env.txt` | EC2 `~/r2run/` | `<RES>/` |
| `pilot.jsonl`、`pilot_env.txt` | EC2 pilot 的目錄 | `<RES>/pilot/` |
| `codesha_r2.txt` | CloudShell，步驟 3 | `<RES>/` |
| `MANIFEST.txt` | `unzip -p deployment/lambda/r2/build/r2.zip MANIFEST.txt` | `<RES>/` |
| `r2_hashes.txt` | 工作站 `deployment/lambda/r2/build/` | `<RES>/` |

複製完在工作站上核對：

```bash
cd <RES> && sha256sum schedule.json r2.jsonl env.txt pilot/pilot.jsonl pilot/pilot_env.txt   # 要和 EC2 上的相同
python3 -I - <<'EOF'
import json
rows = [json.loads(l) for l in open("r2.jsonl") if l.strip()]
sched = json.load(open("schedule.json"))
ids = [r["point"]["point_id"] for r in rows]
print("rows", len(rows), "unique points", len(set(ids)), "scheduled", len(sched["points"]))
print("valid", sum(r["valid"] for r in rows), "code_sha256 values", sorted({r["code_sha256"] for r in rows}))
EOF
```

`rows` 和 `unique points` 都應該是 27000，`code_sha256 values` 只能有一個值，就是 `CODE_SHA256`。這段只數行數和有效數，不讀任何延遲欄位。分析照 R2a 與 R2b 登記的規則做。

## 7. Teardown

結果複製並核對完之後才做這一步。

在 CloudShell：

```bash
cd <CS_R2>
./deploy.sh teardown
aws iam delete-role-policy --role-name "$(aws iam get-instance-profile --instance-profile-name r2-driver-ec2 \
  --query 'InstanceProfile.Roles[0].RoleName' --output text)" --policy-name r2-driver
rm r2.zip
```

- `deploy.sh teardown` 會刪除 `r2-` 開頭的所有函式和它們的 CloudWatch log group（不下載、不讀），以及 role 和 bucket，並寫出 `teardown_<utc>.txt`。最後一行應該是 `left: 0 log groups, 0 functions`。
- 用 Actions → Download file 下載 `teardown_<utc>.txt`，放進 `<RES>/`。
- EC2 不再需要時，在主控台停止或終止它，以免繼續計費。

最後把 `<RES>/` commit 到 r2-lambda。依 CLAUDE.md，結果只能新增，不能覆寫或刪除。
