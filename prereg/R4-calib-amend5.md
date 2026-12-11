# R4-calib 修訂 5：c_dispatch 在 k > 32 的校準，以及 hint 只讀進範圍開頭的規則

> 修訂 `prereg/R4-calib.md` 與修訂 1 到 4，原檔不修改。寫於 2026-12-12，使用者核准（使用者稱它為「校準修訂 3」；檔名 amend3 已用於 C，所以編為 5）。執行前 commit，經 bench_lock 執行。

## 為什麼

規格第八版 §2：c_dispatch 依 k 校準，只在校準過的 k 之間線性內插，不外推。A 只量了 k ∈ {1, 8, 32}，所以 `async_bulk`（每段連續頁一次呼叫）在任何一段超過 32 頁的 plan 上無法預測。v7 的 plan 裡只有 2f_slru 有超過 32 頁的段，最長 4,396 頁。

登記前的 scratch 檢查（`.audit/r4-costmodel.tsv` 74cd187 那一列；200 MB 隨機 scratch 檔，不是 `test.db`，經 bench_lock，kernel 6.17.0-41，`read_ahead_kb` 128）：一次 `POSIX_FADV_WILLNEED` 涵蓋 128、512、4096 頁時，兩種 storage 都只讀進範圍開頭的 32 頁；32 次 128 頁的呼叫讀進 1,024 頁。這和 `warmer.c` 的註解相同。所以 A 的有效性規則（hint 的每一頁都要讀進來）在 k > 32 時會讓每個樣本都無效，而模型假設 bulk hint 涵蓋的頁全部駐留，對超過 32 頁的段是錯的。

## 量什麼

- c_dispatch，k ∈ {128, 512, 4096, 4396}；每個樣本 n 次呼叫，(k, n) = (128, 32)、(512, 8)、(4096, 1)、(4396, 1)。前兩組沿用 A「每個樣本共 4,096 頁」的做法；4396 是 2f_slru 最長的段。
- 兩種 storage（mmap、pread），只有配置 u。
- 量法與 A 的 `dispatch` 相同（`model/microbench/calib.c`；reset、空轉 10 ms、計時 n 次 hint 的迴圈），唯一的差別是送達檢查：`calib` 收到 `--ra-pages P`，P = `read_ahead_kb` × 1024 / 4096，執行時從 `/sys/block/nvme1n1/queue/read_ahead_kb` 讀，不寫死。
- 每格 50 個樣本（每 round 每格 5 個，10 round），共 400 個樣本、8 格。設計在 `run_calib.py` 的 `AMEND5`，config hash `ea5c186d`。推估 2 到 4 分鐘（沒有量過）。

## 有效性

和 A 相同（rc、cold、freq 等），只有 `delivered` 換成：**每次呼叫剛好讀進範圍開頭的 min(k, P) 頁**。`calib` 記錄兩個新欄位：`delivered_head`（每段開頭 min(k, P) 頁中駐留的頁數）與 `ra_pages`（P）。有效的條件是 `delivered` = `delivered_head` = n × min(k, P)：開頭的頁全部讀進來，段內其他頁一頁都沒有。`ra_pages` 為 0 時（A 的樣本）規則和原本相同。

## 統計量

和 A 相同（`model/microbench/summarize.py`）：每格中位數、以 round 為單位的 cluster bootstrap CI（10,000 次），報告半寬是否 ≤ 5%，沒達到也不追加樣本。`summarize.py` 從結果目錄 `env.txt` 的 config hash 認出是 A 還是本修訂的設計。

## 模型的規則修正（登記於此）

`model/costmodel.py`：一次 hint 只讓範圍開頭的 min(k, cap) 頁駐留，cap = `read_ahead_kb` × 1024 / 4096。cap 從校準的 `env.txt` 的 `read_ahead_kb` 讀（main 的環境指紋沒有這個欄位；v7 與 #3 的 `raw.csv` 有 `ra_kb` 欄，in-sample 對照時檢查兩者相同），不寫死 32。證據：上面的 scratch 檢查，以及本修訂在 `test.db` 上的結果。

這條規則只影響每次呼叫超過 cap 頁的 hint。v7 的 plan 中只有 `async_bulk` 的 2f_slru；perpage（k = 1）與 window-chunked（k ≤ 32 = cap）不受影響。合併測試（`model/test_costmodel_merge.py`）把它列為有記錄的規則修正，並確認它不改變 r3、r2 的輸出（兩者都沒有 bulk hint）。

如果本修訂在 `test.db` 上的樣本不符合有效性規則（例如 hint 讀進的不是開頭的 cap 頁），規則修正不採用，照實回報。

## 執行

```
python3 model/microbench/run_calib.py build
python3 -I model/microbench/run_calib.py --design amend5 plan
BENCH_LOCK_WAIT=7200 scripts/bench_lock.sh python3 -I model/microbench/run_calib.py --design amend5 run
python3 -I model/microbench/summarize.py results/<dir> > results/<dir>/calibration.tsv
```

## 已做的程式檢查（不是量測）

2026-12-12，經 bench_lock：`calib` 以 `-Wall -Wextra` 編譯沒有警告。200 MB scratch 檔、假 helper、`--ra-pages 32`，k = 8、128、512、4096、4396 各 1 個樣本、兩種 storage：每次呼叫都剛好讀進開頭的 32 頁（k = 8 時是 8 頁），`delivered` = `delivered_head` = n × min(k, 32)，全部判為有效；把一個樣本的 `delivered` 加 1（段內多一頁）或 `delivered_head` 減 1（開頭少一頁），都判為無效。A 的 config hash 仍是 `235199cd`，`summarize.py` 在 A 的結果目錄上的輸出與已 commit 的 `calibration.tsv` 逐位元相同。資料沒有保留。
