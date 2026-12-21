# R4-calib 修訂 3：C 的私有副本與 warmer 環境

> 修訂 `prereg/R4-calib.md`（commit 6237b8a）的 C 部分。原檔與修訂 1 不修改。寫於 2026-12-11，使用者核准。C 還沒有任何資料。（修訂 2 是 A 的 c_warm，另外登記。）

## 為什麼修訂

C 的第 1 步（`results/2026-12-11-6237b8a-hdrprobe-02c65ceb/`）用新 binary 重跑 B，和 ea3fc66 的 `raw.csv` 有 1 列不同：打亂後的第 1 格，第 26033 頁在存取時已經駐留，查詢後檔案最後約 1,640 頁都駐留。依登記的規則停下。

原因已在 XFS 上的 scratch SQLite DB（20,050 頁，經 bench_lock）確認：用 `shutil.copyfile` 建立副本後立刻跑 probe，reset 之後整個檔案還有 3,666 頁駐留；先 fsync 副本，reset 之後是 0 頁。`POSIX_FADV_DONTNEED` 不清除還沒寫回的頁。V0 只看第 1 到 64 頁，抓不到。

另外，修訂 1 在 A 的 calib 找到的問題（warmer 繼承環境裡的 `WARM_*`）在 probe 的 warmer 呼叫也存在。這次執行的環境沒有 `WARM_*`，但一併修正。

## 修正

1. **建立副本後先 fsync**：`header_ra_probe.py` 與 `header_seq_probe.py` 的私有副本都經 `private_copy()`，複製後 `fsync`。
2. **每格記錄 reset 後整個檔案的駐留頁數**：probe 原本就印出 `resident_after_reset`，現在兩支執行腳本都存下來（B 的 `raw.csv` 與 C 的 `cells.csv` 新增 `resident_after_reset` 欄）。判定程式新增有效性檢查 **Z**：C 的每一格，以及第 1 步的 B 目錄的每一列，這個值都必須是 0；不是就不給判定。
3. **清掉繼承的 `WARM_*`**：`readaround_probe.c` 執行 warmer 前清掉環境裡所有 `WARM_*`；兩支執行腳本在環境有 `WARM_*` 時拒絕開始。scratch 上確認：環境設了 `WARM_DELIVERY=coalesce WARM_CHUNK_PAGES=8` 時，perpage 的 hint 仍以 perpage 送出。

## 第 1 步的比對（取代原本的「逐列相同」的寫法）

新 binary 重跑 B 全部 1,980 格之後：

- 比對原本 B（ea3fc66）就有的欄位，逐列相同才跑第 2 步；新增的 `resident_after_reset` 不參與比對，但每一列都必須是 0（Z）。
- 有差異的列另外標出它是不是原本 B 建立副本後的第 1 格（原本的 B 只建立一次副本，就是 `raw.csv` 的第 1 列：C seed 2 `2f_top28` perpage rep 1）。如果差異正好落在那一格，表示原本的 B 那一格可能也受了還沒寫回的頁影響（使用者 2026-12-11 要求）。不論有無差異，都照實回報。
- 有差異就停下回報，不跑第 2 步。
