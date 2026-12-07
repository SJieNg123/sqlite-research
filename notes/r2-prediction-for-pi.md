# R2a 的預測：資料留在 squashfs 時，prefetch 很可能讓 Lambda 的 end-to-end 變慢

2026-12-07，branch `r2-lambda`。這份說明只用資料庫的 block 結構與 Linux 原始碼推理，沒有使用任何 Lambda latency，所以不影響 #4 的 held-out。

## 結論

在 A（Scattered-Zipf-100K）與 B（Uniform-100K）上，我預測 `Skel`、`Skel+10`、`Dump-N`、`Dump` 在 Lambda 128 MB 與 256 MB 都會讓 e2e_warm 高於 no-prefetch baseline。原因是 squashfs 以 128 KB 的 block 為單位解壓，baseline 的第一個查詢只需要解壓 1 到 2 個冷 block，每個策略在 request path 上卻要解壓 12 到 139 個。C（Tail-Mixed）上，`Skel+10`、`Dump-N`、`Dump` 預測會增加，`Skel` 預測落在 ±10% 的 margin 內，因為它預先解壓的正好是 baseline 查詢本來也要解壓的那兩個 block。這些分類全部直接出自 `prereg/design/r2_block_model.py` 的輸出（`r2_block_model.out` 標為 `registered` 的列），規則寫在腳本裡。

## 推理

Lambda 用唯讀 squashfs 提供 deployment package。squashfs 把檔案切成從檔頭對齊的 block 各自壓縮。論文的 Lambda probe 方法段寫的是「最大 1 MB」，fsdiag 在 Lambda 上量到的實際大小是 128 KB（`statvfs` 與不計時的 span 探測一致）。讀任何一頁，kernel 都會解壓它所在的整個 block（Linux v5.10 `fs/squashfs/file_direct.c` 的 `squashfs_readpage_block`）。所以在 squashfs 上，成本的單位是 block，不是 page。

第二個事實是 hint 的成本落在哪裡。v5.10 的 squashfs 只實作 `.readpage`，沒有 readahead（`fs/squashfs/file.c:498`）。`MADV_WILLNEED` 因此經由 `read_pages` 逐頁呼叫 `readpage`（`mm/readahead.c:144`），在呼叫者的 context 裡用 `submit_bio_wait` 同步等 I/O 再解壓（`fs/squashfs/block.c:119`）。也就是說，送 hint 本身就要付解壓成本，而且這段成本落在 request path 上。

第三個事實是 fresh 環境的初始狀態。函式在 init 開 handle 並 prepare statement，會讀 page 1（整個 schema 都在 page 1），所以 page 1 所在的 block 在第一個 request 前已經解壓好了。

把這三點套到凍結的 unified_v7 頁集合與每個 first query 的實際 B-tree 路徑上（`prereg/design/r2_block_model.py`，輸出在同目錄 `.out`），request path 上要解壓的冷 block 數如下，10 個 seed 的最小值到最大值：

| block 大小 | workload | baseline | Skel | Skel+10 | Dump-N | Dump |
|---|---|---|---|---|---|---|
| 128 KB（實測） | A、B | 1 到 2 | 12 到 13 | 20 到 23 | 22 到 26 | 138 到 139 |
| 128 KB（實測） | C | 2 | 2 | 3 到 4 | 3 到 4 | 14 到 15 |
| 1 MB（對照） | A、B | 1 到 2 | 10 到 11 | 12 到 16 | 12 到 16 | 17 |

`Skel` 的 18 頁在工作站上很便宜，因為 NVMe 一次只讀 4 KB。在 squashfs 上，它們散在 12 個 block，而 baseline 的查詢路徑只碰到其中 1 到 2 個。每解壓一個 block 的成本，在 delivery 和 query 裡是一樣的。所以只要 H-sync 成立，A、B 上每個策略的 request path 都比 baseline 多做數倍的解壓。

## 不確定之處

- Lambda 跑的是 Amazon 的 5.10 分支（`5.10.255-273-275.1133.amzn2`）。它的 squashfs readpage 路徑與 upstream 逐行相同，沒有 backport readahead，所以 hint 依原始碼是同步的。這仍是原始碼推得的結論，R2a 把它登記成假設 H-sync，在 Lambda batch 裡用 hint 呼叫本身的計時檢驗。
- 模型沒有算跨越 block 邊界的 readahead，也沒有算 mmap fault 的 read-around。兩者主要讓 baseline 多解壓，會縮小差距，但每次最多多出一兩個 block。

## 若預測成立，論文在 Lambda 上的結論會怎麼改

- **建議要分開寫。** 資料留在 package（squashfs）時，request path 上的 prefetch 有害，selection 的單位變成 block。工作站上「interior skeleton 是穩定的贏面」的結論，只適用於 page 粒度的儲存。
- **prefetch 要移出 request path。** 兩個候選方向是 init 期間由另一個 thread 送 hint（#3 的 mode，已依 CLAUDE.md 排進同一個 Lambda batch），以及 init 時把資料庫複製到 /tmp（R2b）。兩者的成本都會移到 `Init Duration`，需要和 request 的節省一起報。
- **§2 Lambda 段落有一句要改。** `main.tex` §2.1 說工作站的數字是 Lambda 上這個 state 成本的下界。這對 miss 成本成立，但對 prefetch 的淨效果不成立。在 squashfs 上，prefetch 自己也變貴了。
- **範圍聲明。** 論文要寫明結論取決於儲存的解壓粒度，並列出 Lambda 上資料位置的兩種選擇。

改寫的範圍由您決定。依護欄第 5 條，我不會為了翻轉結果去調整參數。

## 若預測不成立

若 A、B 上 `Skel` 或 `Skel+10` 反而降低 e2e，代表 Lambda 的 kernel 路徑和 upstream 不同，或解壓成本被別的因素蓋過。R2a 的機制檢查（`deliver_read_bytes`、`query_read_bytes` 與 H-sync）會告訴我們是哪一個。工作站的結論那時可以直接延伸到 Lambda。

## 時程

fsdiag（block 大小、kernel 版本、WILLNEED 是否填滿整個 block、DONTNEED 是否有效）已核准 deploy，不量 latency。Lambda 的計時 batch 依 CLAUDE.md 排在 #3 與 #4 之後。
