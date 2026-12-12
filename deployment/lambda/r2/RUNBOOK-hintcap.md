# RUNBOOK：Lambda 上一次 hint 最多讀進幾頁（HC1）

照順序在 AWS CloudShell 做 a 到 e。判定規則在 `prereg/HC1.md`，它已經 commit，本步驟不改它。

- 量測只看駐留，記錄裡沒有任何時間欄位。
- invoke 不 tail log。
- CloudWatch log group 在 teardown 時刪除，不下載、不讀。
- 請不要打開 CloudWatch 主控台，也不要看 Lambda 主控台的 Monitor 分頁。那裡有每次 invocation 的 Duration，而 Lambda 是 #4 的 held-out 平台。

會花錢的部分：

- 4 個函式各 invoke 一次，每次約 30 秒，記憶體 128 MB 或 256 MB。
- 一個 69 MB 的 zip 會在 S3 上放到 teardown 為止。

## 打包紀錄

| 項目 | 值 |
|---|---|
| commit | `1f909647905016235a47ad4f5bedf16d2540ec33`（r2-lambda，打包時工作目錄乾淨，MANIFEST 沒有 uncommitted 標記） |
| 打包時間 | 2026-12-12T10:30:59Z，`deployment/lambda/r2/build.sh hintcap` |
| EXPECT_CODE_SHA256 | `BkO5Yfl9KL8IypRIKeBGoiBol/7ZUy6KfJ017kp+88w=` |
| 函式設定 | 與計時版 R2 相同，都來自 `lambda.conf`：ap-southeast-2、python3.12、x86_64、timeout 300 s、ephemeral 512 MB、記憶體 128 MB 與 256 MB |
| handler | `hintcap.handler`，環境變數 `HINTCAP_STORAGE=package` 或 `tmp` |
| 函式名稱 | `hintcap-package-m128`、`hintcap-tmp-m128`、`hintcap-package-m256`、`hintcap-tmp-m256` |

zip 內容，取自 MANIFEST.txt：

```
5da6d02bdf3af32ef34690a296ff6c294ec852671f3eb80b993a12979fe57eaa  hintcap.py
9d56764ac896a086dad887dbb64d7d088cd62d88cfc891ca6883f08ed28a2644  libr2deliver.so
2504a6b15f4b202b11234549ab1d46e22eb808e0b03a5731236083122237fdd1  test.db
```

## a. 上傳到 CloudShell 的檔案

工作站的來源資料夾是 `/home/sjie/restored-u03/lambda-packages/hintcap-1f90964/`。這是打包結果的固定副本，重新打包不會蓋掉它。

| 檔案 | sha256 |
|---|---|
| `hintcap.zip` | `0643b961f97d28bf08ca944829e046a2206897fed9532e8a7c9d35ee4a7ef3cc` |
| `deploy.sh` | `02bebfa910ff2820c14eb777b0bdbc5a24f2ff22245ebe25c38938b2cfca5438` |
| `lambda.conf` | `ae37aa056a89d0ea15a14851abec47ef4745d2efbb5bcced8066058a570570a2` |

1. 在 CloudShell 用 Actions → Upload file 逐一上傳這三個檔案。檔案會放在家目錄。
2. 在 CloudShell 執行下面的指令。三行都要顯示 `OK`：

```bash
mkdir ~/hintcap && mv ~/hintcap.zip ~/deploy.sh ~/lambda.conf ~/hintcap/ && cd ~/hintcap && chmod +x deploy.sh
sha256sum -c <<'EOF'
0643b961f97d28bf08ca944829e046a2206897fed9532e8a7c9d35ee4a7ef3cc  hintcap.zip
02bebfa910ff2820c14eb777b0bdbc5a24f2ff22245ebe25c38938b2cfca5438  deploy.sh
ae37aa056a89d0ea15a14851abec47ef4745d2efbb5bcced8066058a570570a2  lambda.conf
EOF
```

3. 確認帳號裡沒有之前留下的 `hintcap-*` 函式。下面的指令應該印出 `0`：

```bash
aws lambda list-functions --region ap-southeast-2 --query "length(Functions[?starts_with(FunctionName, 'hintcap-')])" --output text
```

如果印出的不是 `0`，請先做 d（teardown），再從 b 開始。

## b. deploy 與 invoke

```bash
cd ~/hintcap
PREFIX=hintcap EXPECT_CODE_SHA256='BkO5Yfl9KL8IypRIKeBGoiBol/7ZUy6KfJ017kp+88w=' ./deploy.sh hintcap
```

這個指令依序做：

1. 建 S3 bucket `hintcap-<帳號>-ap-southeast-2`，並上傳 zip。
2. 建 IAM role `hintcap-lambda`，只附 `AWSLambdaBasicExecutionRole`。
3. 對每個函式：
   - 建立函式，設定 maximum-retry-attempts 0；
   - 檢查 CodeSha256 和設定，不一致就停下，不 invoke；
   - invoke 一次，不帶 `--log-type`。

輸出的檔案：

- `hintcap_package_m128.json`
- `hintcap_tmp_m128.json`
- `hintcap_package_m256.json`
- `hintcap_tmp_m256.json`
- `codesha_hintcap.txt`：deploy.sh 對每個函式寫一行 CodeSha256 比對（expected、zip、deployed），再寫一行設定。

每個函式畫面上只印一行，格式是 `ok, invocation 1 controls usable True`，或 `error: …`。

出錯時：

- **還沒有任何 `hintcap_*.json` 時就失敗**（例如 IAM role 還沒生效）：做 d，再重做 b。
- **已經有任何一個 JSON**：不要重跑。做 c 和 d，把 e 列的檔案全部帶回來。是否重跑由新的 prereg 決定。
- **deploy.sh 拒絕執行**，訊息是「exists: run teardown first」或「hintcap_*.json already here」：這是防止同一個 environment 被 invoke 第二次，不要繞過它。

## c. 確認 CodeSha256 和打包時一致

b 的 `check` 在每次 invoke 前已經比對過，結果在 `codesha_hintcap.txt`。teardown 前再手動查一次，結果另存：

```bash
cd ~/hintcap
for fn in hintcap-package-m128 hintcap-tmp-m128 hintcap-package-m256 hintcap-tmp-m256; do
  aws lambda get-function-configuration --region ap-southeast-2 --function-name "$fn" \
    --query '[FunctionName, CodeSha256]' --output text
done | tee codesha_manual.txt
grep -c 'BkO5Yfl9KL8IypRIKeBGoiBol/7ZUy6KfJ017kp+88w=' codesha_manual.txt   # 應該印出 4
grep -c '^!!!' codesha_hintcap.txt                                           # 應該印出 0
```

## d. teardown（連 CloudWatch log group 一起刪）

```bash
cd ~/hintcap
PREFIX=hintcap ./deploy.sh teardown
```

這個指令刪除下列資源，並寫出 `teardown_<UTC 時間>.txt`：

- 4 個 `hintcap-*` 函式；
- 它們的 log group `/aws/lambda/hintcap-*`，不下載、不讀；
- role `hintcap-lambda`；
- S3 bucket。

檢查最後一行，應該是 `left: 0 log groups, 0 functions`：

```bash
tail -1 teardown_*.txt
```

如果最後一行不是這樣，例如 log group 晚了一點才建立：

1. 等一分鐘。
2. 再跑一次 `PREFIX=hintcap ./deploy.sh teardown`。

收件時看的是最新一份 teardown 檔。

## e. 帶回工作站的檔案

1. 在 CloudShell 打包並算 sha256：

```bash
cd ~/hintcap
tar czf hintcap_return.tgz hintcap_package_m128.json hintcap_tmp_m128.json hintcap_package_m256.json \
  hintcap_tmp_m256.json codesha_hintcap.txt codesha_manual.txt teardown_*.txt
sha256sum hintcap_return.tgz
```

2. 用 Actions → Download file 下載 `/home/cloudshell-user/hintcap/hintcap_return.tgz`。把 `sha256sum` 印出的值一起告訴我。
3. 在工作站上放到 `/home/sjie/restored-u03/lambda-inbox/hintcap-1f90964/`。這個資料夾在 repo 外，不要直接放進 `results/`。解開：

```bash
mkdir -p /home/sjie/restored-u03/lambda-inbox/hintcap-1f90964
cd /home/sjie/restored-u03/lambda-inbox/hintcap-1f90964
sha256sum hintcap_return.tgz          # 要和 CloudShell 印出的相同
tar xzf hintcap_return.tgz
```

4. 確認下載完整之後，可以刪掉 CloudShell 上的 `~/hintcap`。

## 之後由我處理（不在 CloudShell）

```bash
python3 -I deployment/lambda/r2/hintcap_ingest.py ingest /home/sjie/restored-u03/lambda-inbox/hintcap-1f90964 \
  /home/sjie/restored-u03/lambda-packages/hintcap-1f90964/hintcap.zip \
  'BkO5Yfl9KL8IypRIKeBGoiBol/7ZUy6KfJ017kp+88w=' <執行日 YYYYMMDD> --write
```

這個指令依序做：

1. 檢查 `prereg/HC1.md` 列的每一條有效性。
2. 寫出 `results/<日期>-1f9096479050-<config hash>/`，內容是 config.txt、帶回的檔案、summary.json 和 summary.txt。
3. 依 HC1 的規則算出 Lambda 的 `chunk_pages`。

任何一條檢查不過就不寫，並列出原因。
