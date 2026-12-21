# R4-calib 修訂 6：madvise(MADV_WILLNEED) 的 c_dispatch

> 修訂 `prereg/R4-calib.md` 與修訂 1 到 5，原檔不修改。寫於 2026-12-13，使用者核准。執行前 commit（含判定與有效性規則），經 bench_lock 執行。

## 為什麼

#3 確認：工作站的 warmer 與 harness 用 `posix_fadvise(POSIX_FADV_WILLNEED)` 送 hint，Lambda 的 R2 handler 與 HC1 用 `madvise(MADV_WILLNEED)`，作用在 `mmap(PROT_READ, MAP_SHARED)` 的 mapping 上（`deployment/lambda/r2/deliver.c`，r2-lambda branch：`r2_deliver_willneed`、`r2_deliver_willneed_timed` 每頁一次，`r2_deliver_willneed_ranges` 每段一次）。A 的 c_dispatch 量的是 `posix_fadvise`，所以 `model/costmodel.py` 目前給 Lambda 的 c_dispatch 區間用錯了 hint 呼叫。規格 §5（第十一版）要求 Lambda 的 c_dispatch 用工作站上 madvise 的校準值。

## 量什麼

- 量名 `dispatch_madv`：每個樣本 n 次 `madvise(map + (p - 1) × 4096, k × 4096, MADV_WILLNEED)`，作用在該樣本開檔後建立的 `mmap(NULL, 檔案大小, PROT_READ, MAP_SHARED, fd, 0)` 上（`calib.c` 的 `map_file`，和 Lambda handler 相同的保護與共享方式）。其餘和 A 的 `dispatch` 完全相同：同一個 `calib.c` 路徑、reset、空轉、等待、計時 n 次呼叫的迴圈與 j = 1, 2, 4, … 的累計時間、送達檢查、每個樣本記錄的欄位（頻率、cgroup 節流計數、閒置時間等）。
- storage 只有 mmap（madvise 需要 mapping；`calib` 拒絕 `dispatch_madv` 配 pread）。
- k ∈ {1, 8, 32}，(k, n) = (1, 4096)、(8, 512)、(32, 128)，和 A 相同。
- 配置 u、b100、b14，參數和 A 相同（b100、b14 在 systemd scope 內，CPUQuota 7%）。
- 每格 50 個樣本（每 round 每格 5 個，10 round），共 450 個樣本、9 格。設計在 `model/microbench/run_calib.py` 的 `AMEND6`，config hash `219acba9`。推估 2 到 4 分鐘（沒有量過；b 配置每個樣本多等 100 ms，可能更久）。

## 有效性（和 A 的 `dispatch` 相同）

`rc`（每次呼叫都回傳 0）、`cold`（reset 後整個檔案沒有駐留頁）、`cpu_max`（b 配置的 `cpu.max` 等於設定）、`freq`（三次頻率讀數都大於 0）、`delivered`（hint 的每一頁都在 2 秒內駐留：`delivered` = n × k）。

## 判定（校準值怎麼用）

- 每格的值是有效樣本 per-call 時間（總時間 / n）的中位數；CI 是以 round 為單位的 cluster bootstrap（10,000 次）；半寬 ≤ 5% 的目標照實報告，沒達到也不追加樣本（和 A 相同，`summarize.py`）。
- 沒有任何有效樣本的格子視為未校準，模型對它回傳 None 並說明原因，不拿 `posix_fadvise` 的值代替。
- `model/costmodel.py` 的 `predict_lambda`：c_dispatch(k) 的區間改成這三個配置的 `dispatch_madv`（storage mmap）的最小值與最大值，各配置內在校準的 k 之間線性內插、不外推（規格 §2、§5）。madvise 作用在 mapping 上，和 SQLite 在 Lambda 上走 mmap 或 pread 無關，所以兩種 read path 用同一組值。`posix_fadvise` 的 `dispatch` 值仍用於工作站。

## 執行

```
python3 model/microbench/run_calib.py build
python3 -I model/microbench/run_calib.py --design amend6 plan
BENCH_LOCK_WAIT=7200 scripts/bench_lock.sh python3 -I model/microbench/run_calib.py --design amend6 run
python3 -I model/microbench/summarize.py results/<dir> > results/<dir>/calibration.tsv
```

## 已做的程式檢查（不是量測）

2026-12-13，經 bench_lock：`calib` 以 `-Wall -Wextra` 編譯沒有警告。XFS 上 200 MB 隨機 scratch 檔（不是 `test.db`）、假 helper（只對 scratch 檔 fsync 與 `POSIX_FADV_DONTNEED`）、配置 u，`dispatch_madv` 與 `dispatch` 的 (1, 4096)、(8, 512)、(32, 128) 各 2 個樣本：12 個全部有效，`rc` 0，`delivered` 4096，`majflt` 與 `minflt` 0。`dispatch_madv` 配 pread 時 `calib` 以 exit 2 拒絕。A 與修訂 5 的 config hash 不變（`235199cd`、`ea5c186d`），`summarize.py` 在兩者的結果目錄上的輸出和已 commit 的 `calibration.tsv` 逐位元相同。資料沒有保留。
