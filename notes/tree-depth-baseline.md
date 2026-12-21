# 樹深 baseline 與 root-only prefetch：改論文時用

記錄日期 2026-12-10，branch `r4-costmodel`。每一項都附來源。

## 1. 現有的兩個 Skel-N 就是兩種樹深 baseline

- 參考資料庫的三棵 B+tree（table `items`、index `idx_items_k1`、`idx_items_k2`）深度都是 3，也就是 root、一層 interior、leaf。root 是第 2、3、4 頁。interior 共 92 頁，分別是 3 個 root 加上 50、19、20 個第二層頁。來源：`prereg/design/btree_shape.out`。
- 所以「root 加前一兩層」只有兩種取法：3 個 root，或全部 92 個 interior。再往下一層就是 leaf。
- `layers_5` 是第 2、3、4、674、675 頁，也就是 3 個 root 加上 2 個 table 的第二層頁。來源：`results/main/work/hotset_A_orig_layers_5.csv` 和 `pipeline/preparation/layout_rewriter/runs/classify_before.csv`。
- `layers_92` 是全部 92 個 interior，等於「root 加第二層」。順序對一個完整集合沒有影響。
- 因此 main.tex:199 寫的「offset order does not encode tree depth in SQLite's default layout」在這個資料庫不成立。offset 順序最前面的三頁正好是三個 root。改論文時，`Skel-5` 和 `Skel-92` 應該改稱為依樹深取頁的結構 baseline（root 加兩頁，以及全部 interior），不再叫 control。

## 2. 為什麼只取 root 幾乎沒有效果：已用腳本驗證

上一輪我推測原因是 mmap 的 read-around。這個推測的機制是錯的，結論是對的。

**方法。** `model/probes/readaround_probe.c`（commit efc8867）連結 harness 同一份 SQLite 3.46.1。它照 harness 的預設狀態，在 reset 之前開好 handle 並 prepare 語句（mmap_size 等於檔案大小，cache_size = 0）。reset 只針對單一檔案：在自己的 mapping 上做 madvise COLD、PAGEOUT、DONTNEED，再做 `POSIX_FADV_DONTNEED`。它不清整台機器的 cache，並且在 XFS 上的私有副本執行。VFS shim 在 SQLite 每次 `xRead` 和 `xFetch` 之前，用 mincore 查那一頁是否已經駐留。兩個 id 取自 workload A 和 C 的第一個操作（155 和 590000），每組只跑一次。這是描述性的檢查，沒有事先登記。預測在執行前寫進了 `.audit/r4-costmodel.tsv`。輸出在 `results/2026-12-10-efc8867-readaround/`。

**觀察。** 所有 arm 都看得到以下幾點：

1. 第一個 query 的第一次存取，是對第 1 頁 offset 24 的 16 byte `xRead`，也就是 SQLite 檢查 change counter。這是一次 buffered `pread`，不是 mmap fault。除了 hint 第 1 頁的 arm 之外，它都是冷讀。
2. baseline 中，這次 `pread` 的 readahead 讀進第 1 到 12 頁（`resident_after_query 1-12`）。所以 SQLite 接著 fetch root 第 2 頁時，它已經駐留（`resident_before=1`）。root 在 baseline 本來就不花一次冷讀。
3. hint 第 2 到 4 頁會讓那次 `pread` 的 readahead 變短。roots arm 和 layers5 arm 在 id 590000 上只剩第 1 到 4 頁駐留。id 155 的 leaf 是第 9 頁，在 baseline 落在免費的 12 頁裡。在 roots、layers5、interior92 三個 arm 中，它反而變成一次冷讀。
4. hint 只有第 1 頁時，`pread` 會命中 cache，不觸發 readahead。這時 root 第 2 頁變成一次冷的 mmap fault，它的 read-around 才讀進第 1 到 32 頁。

**冷讀次數。** 下表計入第 1 頁的冷 `pread`，再加上 `majflt`。

| arm | id 155（A） | id 590000（C） |
|---|---|---|
| none | 2（p1 pread、674） | 3（p1 pread、26007、25897） |
| roots {2,3,4} | 3（p1、674、9） | 3 |
| layers5 | 2（p1、9） | 3 |
| page1 {1} | 2（2、674） | 3（2、26007、25897） |
| interior92 | 2（p1、9） | 2（p1、25897） |

**結論。** 只取 root 不會省下任何冷讀，因為 header 的那次 `pread` 已經把 root 免費讀進來。hint 還可能縮短那次 readahead，讓原本免費的頁變成冷讀。這裡只看了兩個 id，各跑一次，所以表中的次數是個例，不是比率。

## 3. 對 cost model 的影響

- 「省下的冷讀」不能用「hint 集合和路徑的交集」來算。readahead window 會產生免費的命中，而 hint 會改變這些 window：header `pread` 的 window 是 12 頁，mmap fault 的 read-around 是 32 頁。K 必須由 `cold_reads()` 重播時模擬這些 window。#3 的 `r3_pread_probe` 用了 `HEAD_PAGES = 12`，和這裡的觀察一致。之後要確認 `cold_reads()` 也模擬了「hint 縮短 readahead」這個效果。
- 第 1 頁的冷 `pread` 出現在 `Dump` 以外的每個 arm。這和 main.tex §2.1 說「每個精確 set 都多付一次 miss」一致。
