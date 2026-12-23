> **DRAFT. 不算登記。** 這份草稿放在 `prereg/drafts/`，可以修改。登記時另存為 `prereg/R2R3-analysis.md` 並 commit，之後不再修改。登記要在任何 R2 或 R3 的資料複製回工作站之前。

# R2R3-analysis：R2a、R2b、R3 的分析實作中，登記文字沒有規定的四個選擇

> 起草：2026-12-24。`prereg/R2a.md`、`prereg/R2b.md`（5b268f1）與 `prereg/R3.md`（778248f）維持原樣，本檔不改它們的任何規則。下面四項是寫分析程式時，登記文字沒有寫明、必須由實作決定的地方。四項都在任何 R2 或 R3 資料存在於工作站之前決定，程式只用合成資料測試過。

## 1. R2 的最少 seed 數：8

**登記文字。** R2a〈指標〉：先算每一對的 R(M)，同一個 instance 內取 3 個 rep 的中位數，再對 10 個 instance 等權平均；95% CI 用以 seed 為單位的 bootstrap。R2a 沒有寫一格少了 instance 時怎麼處理。

**決定。**
- 一個 instance（seed）在某一格沒有任何有效的對時，從該格排除，並記錄 n_instances（該格用到的 seed 數）。
- n_instances ≥ 8 才判定，否則記為「不判定」（`no verdict`），照實回報，不追加 run。
- R2a 與 R2b 都適用。

**理由。** 與 R3 的門檻相同（`prereg/R3.md`〈指標〉：n_instances ≥ 8 才判定）。PI 指示 R5 也用同一個門檻，三個實驗一致。

**實作。** `scripts/r2_analysis.py` 的 `MIN_INSTANCES`（r2-lambda，fbed3b4）。

## 2. R2 隔著中斷的對：兩點的 utc_start 相差超過 120 秒

**登記文字。** R2a〈樣本、執行與有效性〉：driver 中斷後從下一個未跑的點續跑，所以一對的兩點可能隔著中斷。這樣的對照樣使用，每一列記下開始的 UTC 時間（`utc_start`），回報時列出隔著中斷的對數。R2a 沒有寫怎麼從紀錄判斷一對隔著中斷。

**決定。**
- 一對兩點的 `utc_start` 相差超過 120 秒，就計為隔著中斷。
- 這些對照樣使用。回報它們的對數，以及每一對的 pair_id 和相差的秒數（`analysis/split_pairs.tsv`）。

**理由。** driver 對一個點依序做設定更新、等 waiter、冷啟動（init 最多 10 s，含 lead arm 的提前量），再 invoke 一次。正常情況下，這些合計遠低於 120 秒，所以相差更久就表示 driver 在兩點之間停過。`utc_start` 只記到秒。

**實作。** `scripts/r2_analysis.py` 的 `SPLIT_GAP_S`（fbed3b4）。

## 3. R2b 超過 init 限制的判斷

**登記文字。** R2b〈額外的有效性條件〉：每個點的 init 必須在 Lambda 的 init 限制內完成，REPORT 必須有 `Init Duration`。複製 103 MB 若在 128 MB 超出 init 限制，該記憶體大小的 R2b 作廢並回報，不改設計重跑。R2b 沒有寫怎麼判斷「複製超出 init 限制」。

**決定。**
- 對每一種記憶體大小，計算比例：分子是有 driver 紀錄、但缺少 REPORT `Init Duration` 的 /tmp 點數，分母是排程裡這個記憶體大小的所有 /tmp 點數。
- 比例**超過 20%** 時，判定這個記憶體大小的 R2b 超過 init 限制。這個記憶體大小的所有 R2b 格都不判定，原因寫明，照實回報。
- 比例在 20% 以內時，缺少 `Init Duration` 的點，依 R2a 的有效性規則只作廢它自己和它的整對。
- 沒有跑的點（排程裡有、紀錄裡沒有）不算進分子。它們本來就以「not run」作廢。
- R2a（package）沒有這條規則。

**理由。**
- on-demand 的 init 超過 10 s 時，REPORT 不會有 `Init Duration`（R2a〈Lambda 計時 batch 的時間估算〉）。所以這是複製超出限制的訊號。
- 單一點缺少 `Init Duration` 也可能是偶發的平台事件，不代表這個記憶體大小的複製本身超出限制。
- 20% 與 R2a 的作廢率門檻相同。

**實作。** `scripts/r2_analysis.py` 的 `r2b_init_limit` 與 `INIT_VOID_MAX`（fbed3b4）。

## 4. R3 的 bootstrap 亂數種子：42

**登記文字。** R3〈指標〉：95% CI 用 percentile bootstrap，以 seed 為單位重抽 10,000 次。R3 沒有寫亂數種子。〈圖〉的陰影是 seed bootstrap 的 95% CI，也沒有寫種子。

**決定。**
- R3 的判定與圖的陰影都用 `random.Random(42)` 產生的同一組重抽。重抽依樣本數各產生一次，每一格共用。
- 判定的 CI：每次重抽的平均值排序後，取從 0 起算的位置 250 與 9,750。
- 圖的陰影：曲線是各 seed 的中位數，所以陰影取每次重抽的中位數，排序後同樣取位置 250 與 9,750。

**理由。** repository 的 `tools/stats_uncertainty.py` 的 bootstrap 用 42，取 CI 的方式也相同。R2 的種子 20261221 是 R2a 自己登記的，不受影響。

**實作。**
- `scripts/r3_analysis.py` 的 `BOOT_SEED`（main 與 final-batch，1f1b4ce）。
- `scripts/r3_descriptive.py` 的圖的陰影使用 r3_analysis 的同一組抽樣（r3-descriptive，7fe1cc2）。
