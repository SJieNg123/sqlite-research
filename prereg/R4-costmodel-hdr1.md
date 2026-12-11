# R4-costmodel-hdr1：hdr1 冷讀事件只讀進第 1 頁（`model/costmodel.py` 的規則修正）

> 新檔，不修改任何已 commit 的 prereg 檔。寫於 2026-12-12，使用者在 costmodel 的 interrogate（`.audit/r4-costmodel.tsv` 的 `interrogate-costmodel` 一列，發現 6）之後要求。這是模型規則的登記，不是量測：沒有新的實驗，不跑 benchmark，不讀任何 Lambda 資料。

## 這是什麼決定

**這是 C 判定之後另外做的決定，不是 C 判定的一部分。** C（header 冷讀規則的 held-out 驗證，`prereg/R4-calib.md` 與修訂 3）的判定是「不通過」，依當時登記的備用規則，mmap 設定的 `cold_reads()` 維持 `readaround`，pread 設定維持 `head12`。這兩點不變，C 的判定也不因本檔改變。本檔只改一種事件帶進哪些頁。

## 規則

hdr1 事件是「第 1 頁是冷的，而第 2 頁已經駐留」時的 header 讀取（規格 `notes/costmodel-spec.md` §3）。

- 修正前：hdr1 事件的成本用 L_hdr,1（只讀第 1 頁的事件），但駐留集合照所用的頁規則填：`readaround` 填第 1 到 16 頁，`head12` 填第 1 到 12 頁，`page` 填第 1 頁。事件的種類和它帶進的頁不一致。
- 修正後：hdr1 事件在每一種頁規則（`page`、`readaround`、`head12`）下都只讓第 1 頁駐留，和規格 §3「cold over page 1 only (page 2 already resident)」一致。
- 不變的部分：hdr4 事件（第 1 頁是冷的，第 2 頁不在）與其他冷讀照原本的頁規則；squashfs 沒有 header 事件；事件種類的判斷仍然只看第 2 頁是否駐留。

## 證據

1. 探測 B：H3 對查詢讀到的每一頁都成立，1,860/1,860（`results/2026-12-10-ea3fc66-hdrprobe-02c65ceb/judge.txt`）。
2. C 的 held-out 有 165 組不符，沒有一組落在 header 範圍（第 1 到 12 頁）（`results/2026-12-11-9957860-hdrseq-bbc425e8/mismatch.txt`）。
3. 探測 D：CPU 保持忙碌時，每一個樣本都只讀第 1 頁（兩種 storage 的忙等格都是 50/50，`results/2026-12-11-ae4f160-hdr1delay-88d934c3/judge.txt`）。

限制，照實寫出：

- B 與 C 受測的規則，條件是「第 2 到 4 頁有任何一頁已 hint」；模型的 hdr1 條件是「第 2 頁駐留」（規格 §3）。v7 凍結的 260 個 plan 檔中，沒有一個 hint 了第 3 或第 4 頁而沒有第 2 頁（2026-12-12 檢查 `results/unified_v7/seed*/main/work/hotset_*_orig_*.csv`），所以在這些 plan 上兩個條件相同。
- 探測 D 在第一個查詢前 sleep 100 ms 的格子不是每次只讀第 1 頁（pread 47/50 讀進第 1 到 4 頁；mmap 判定為「無法判定」）。所以這條規則對應的是 CPU 忙到第一個查詢的配置。會先 sleep 的配置，模型照規格 §3 只給區間、不給點預測，本檔不改這一點。
- 三項證據都在 mmap 設定（harness）下取得的探測或其延伸；pread 設定（`head12`）下的 hdr1 事件只有探測 D 的 pread 樣本直接量過。

## 影響的輸出

`model/costmodel.py r2` 的輸出不變，和 `model/reference/r2_block_model.out` 逐位元相同（squashfs 沒有 header 事件）。

`model/costmodel.py r3` 的輸出有 141 格和 `model/reference/r3_cumulative_model.out` 不同，分布在 61 行，其餘逐位元相同。依表格分：

- `# calibration 2: first-query latency (us) of each plan under per-page delivery, model vs unified_v7`：6 格
- `# cumulative latency (us), median over seeds, c_miss scale 1`：92 格
- `# registered classes (R vs reference, all 10 seeds, margin 0.10)`：43 格

其中登記類別（`# registered classes` 表的 M 欄）有 17 格改變：

| 行 | 列 | 欄名 | 原值 | 新值 |
|---|---|---|---|---|
| 144 | harness / A / baseline / Skel serial-perpage | M=1 | decrease | undetermined |
| 145 | harness / A / baseline / Skel serial-chunked | M=1 | decrease | undetermined |
| 147 | harness / A / baseline / Skel+10 serial-perpage | M=1 | decrease | undetermined |
| 148 | harness / A / baseline / Skel+10 serial-chunked | M=1 | decrease | undetermined |
| 153 | harness / A / baseline / Dump-N serial-perpage | M=1 | decrease | undetermined |
| 154 | harness / A / baseline / Dump-N serial-chunked | M=1 | decrease | undetermined |
| 156 | harness / A / baseline / Dump hybrid | M=1 | decrease | undetermined (model) |
| 219 | sqlite_default / A / baseline / Skel serial-perpage | M=1 | undetermined (model) | undetermined |
| 220 | sqlite_default / A / baseline / Skel serial-chunked | M=1 | undetermined (model) | undetermined |
| 222 | sqlite_default / A / baseline / Skel+10 serial-perpage | M=1 | undetermined (model) | undetermined |
| 222 | sqlite_default / A / baseline / Skel+10 serial-perpage | M=2 | decrease | undetermined (model) |
| 223 | sqlite_default / A / baseline / Skel+10 serial-chunked | M=1 | undetermined (model) | undetermined |
| 223 | sqlite_default / A / baseline / Skel+10 serial-chunked | M=2 | decrease | undetermined (model) |
| 228 | sqlite_default / A / baseline / Dump-N serial-perpage | M=1 | undetermined (model) | undetermined |
| 228 | sqlite_default / A / baseline / Dump-N serial-perpage | M=2 | decrease | undetermined (model) |
| 229 | sqlite_default / A / baseline / Dump-N serial-chunked | M=1 | undetermined (model) | undetermined |
| 229 | sqlite_default / A / baseline / Dump-N serial-chunked | M=2 | decrease | undetermined (model) |

**本檔不修改 r3-overlap 的 `prereg/design/r3_cumulative_model.out`，也不修改 R3 的任何登記。** 上面的新值只是 `model/costmodel.py` 在這條規則下的輸出；R3 要不要改引用新值，由使用者與 PI 決定。

全部 141 格如下。這張表由 `python3 -I model/rule_changes.py markdown hdr1-page-1-only` 從 `model/rule_change_cells.tsv` 產生，該檔由 `python3 -I model/rule_changes.py record hdr1-page-1-only` 比對程式輸出與 reference 寫出，沒有手打的數值。行、欄從 1 起算，欄以 tab 分隔。

| 輸出 | 行 | 欄 | 列 | 欄名 | 原值 | 新值 |
|---|---|---|---|---|---|---|
| r3 | 12 | 3 | A / Skel | predicted(min/med/max) | 306/628/723 | 514/628/723 |
| r3 | 12 | 5 | A / Skel | median |pred/meas - 1| | 0.16 | 0.17 |
| r3 | 13 | 3 | A / Skel+10 | predicted(min/med/max) | 306/598/723 | 354/598/723 |
| r3 | 13 | 5 | A / Skel+10 | median |pred/meas - 1| | 0.19 | 0.31 |
| r3 | 14 | 3 | A / Dump-N | predicted(min/med/max) | 306/598/723 | 354/598/723 |
| r3 | 14 | 5 | A / Dump-N | median |pred/meas - 1| | 0.19 | 0.29 |
| r3 | 32 | 5 | harness / A / Skel+10 serial-perpage | M=2 | 871 | 899 |
| r3 | 33 | 5 | harness / A / Skel+10 serial-chunked | M=2 | 869 | 896 |
| r3 | 34 | 5 | harness / A / Skel+10 overlap@lo | M=2 | 770 | 796 |
| r3 | 40 | 5 | harness / A / Dump-N serial-perpage | M=2 | 762 | 798 |
| r3 | 41 | 5 | harness / A / Dump-N serial-chunked | M=2 | 763 | 800 |
| r3 | 42 | 5 | harness / A / Dump-N overlap@lo | M=2 | 662 | 697 |
| r3 | 47 | 7 | harness / B / Skel serial-perpage | M=10 | 3181 | 3202 |
| r3 | 47 | 8 | harness / B / Skel serial-perpage | M=20 | 5723 | 5760 |
| r3 | 47 | 9 | harness / B / Skel serial-perpage | M=50 | 11933 | 12069 |
| r3 | 47 | 10 | harness / B / Skel serial-perpage | M=100 | 20261 | 20398 |
| r3 | 48 | 7 | harness / B / Skel serial-chunked | M=10 | 3181 | 3200 |
| r3 | 48 | 8 | harness / B / Skel serial-chunked | M=20 | 5722 | 5758 |
| r3 | 48 | 9 | harness / B / Skel serial-chunked | M=50 | 11931 | 12067 |
| r3 | 48 | 10 | harness / B / Skel serial-chunked | M=100 | 20259 | 20397 |
| r3 | 49 | 7 | harness / B / Skel overlap@lo | M=10 | 3094 | 3114 |
| r3 | 49 | 8 | harness / B / Skel overlap@lo | M=20 | 5636 | 5673 |
| r3 | 49 | 9 | harness / B / Skel overlap@lo | M=50 | 11845 | 11981 |
| r3 | 49 | 10 | harness / B / Skel overlap@lo | M=100 | 20173 | 20310 |
| r3 | 51 | 7 | harness / B / Skel+10 serial-perpage | M=10 | 3196 | 3218 |
| r3 | 51 | 8 | harness / B / Skel+10 serial-perpage | M=20 | 5737 | 5774 |
| r3 | 51 | 9 | harness / B / Skel+10 serial-perpage | M=50 | 11931 | 12067 |
| r3 | 51 | 10 | harness / B / Skel+10 serial-perpage | M=100 | 20140 | 20277 |
| r3 | 52 | 7 | harness / B / Skel+10 serial-chunked | M=10 | 3193 | 3214 |
| r3 | 52 | 8 | harness / B / Skel+10 serial-chunked | M=20 | 5734 | 5771 |
| r3 | 52 | 9 | harness / B / Skel+10 serial-chunked | M=50 | 11930 | 12065 |
| r3 | 52 | 10 | harness / B / Skel+10 serial-chunked | M=100 | 20136 | 20273 |
| r3 | 53 | 7 | harness / B / Skel+10 overlap@lo | M=10 | 3094 | 3114 |
| r3 | 53 | 8 | harness / B / Skel+10 overlap@lo | M=20 | 5636 | 5673 |
| r3 | 53 | 9 | harness / B / Skel+10 overlap@lo | M=50 | 11832 | 11968 |
| r3 | 53 | 10 | harness / B / Skel+10 overlap@lo | M=100 | 20036 | 20173 |
| r3 | 59 | 7 | harness / B / Dump-N serial-perpage | M=10 | 3196 | 3216 |
| r3 | 59 | 8 | harness / B / Dump-N serial-perpage | M=20 | 5738 | 5774 |
| r3 | 59 | 9 | harness / B / Dump-N serial-perpage | M=50 | 11932 | 12068 |
| r3 | 59 | 10 | harness / B / Dump-N serial-perpage | M=100 | 20138 | 20275 |
| r3 | 60 | 7 | harness / B / Dump-N serial-chunked | M=10 | 3197 | 3217 |
| r3 | 60 | 8 | harness / B / Dump-N serial-chunked | M=20 | 5737 | 5774 |
| r3 | 60 | 9 | harness / B / Dump-N serial-chunked | M=50 | 11932 | 12068 |
| r3 | 60 | 10 | harness / B / Dump-N serial-chunked | M=100 | 20139 | 20277 |
| r3 | 61 | 7 | harness / B / Dump-N overlap@lo | M=10 | 3094 | 3114 |
| r3 | 61 | 8 | harness / B / Dump-N overlap@lo | M=20 | 5636 | 5673 |
| r3 | 61 | 9 | harness / B / Dump-N overlap@lo | M=50 | 11832 | 11968 |
| r3 | 61 | 10 | harness / B / Dump-N overlap@lo | M=100 | 20036 | 20173 |
| r3 | 64 | 7 | harness / B / Dump hybrid@hi | M=10 | 3181 | 3202 |
| r3 | 64 | 8 | harness / B / Dump hybrid@hi | M=20 | 5723 | 5760 |
| r3 | 64 | 9 | harness / B / Dump hybrid@hi | M=50 | 11933 | 12069 |
| r3 | 64 | 10 | harness / B / Dump hybrid@hi | M=100 | 20261 | 20398 |
| r3 | 89 | 5 | sqlite_default / A / Skel+10 serial-perpage | M=2 | 871 | 899 |
| r3 | 90 | 5 | sqlite_default / A / Skel+10 serial-chunked | M=2 | 869 | 896 |
| r3 | 91 | 5 | sqlite_default / A / Skel+10 overlap@lo | M=2 | 770 | 796 |
| r3 | 97 | 5 | sqlite_default / A / Dump-N serial-perpage | M=2 | 762 | 798 |
| r3 | 98 | 5 | sqlite_default / A / Dump-N serial-chunked | M=2 | 763 | 800 |
| r3 | 99 | 5 | sqlite_default / A / Dump-N overlap@lo | M=2 | 662 | 697 |
| r3 | 104 | 7 | sqlite_default / B / Skel serial-perpage | M=10 | 3186 | 3203 |
| r3 | 104 | 8 | sqlite_default / B / Skel serial-perpage | M=20 | 5916 | 5947 |
| r3 | 104 | 9 | sqlite_default / B / Skel serial-perpage | M=50 | 14086 | 14103 |
| r3 | 104 | 10 | sqlite_default / B / Skel serial-perpage | M=100 | 27716 | 27762 |
| r3 | 105 | 7 | sqlite_default / B / Skel serial-chunked | M=10 | 3185 | 3201 |
| r3 | 105 | 8 | sqlite_default / B / Skel serial-chunked | M=20 | 5914 | 5945 |
| r3 | 105 | 9 | sqlite_default / B / Skel serial-chunked | M=50 | 14085 | 14102 |
| r3 | 105 | 10 | sqlite_default / B / Skel serial-chunked | M=100 | 27715 | 27760 |
| r3 | 106 | 7 | sqlite_default / B / Skel overlap@lo | M=10 | 3098 | 3115 |
| r3 | 106 | 8 | sqlite_default / B / Skel overlap@lo | M=20 | 5828 | 5859 |
| r3 | 106 | 9 | sqlite_default / B / Skel overlap@lo | M=50 | 13999 | 14015 |
| r3 | 106 | 10 | sqlite_default / B / Skel overlap@lo | M=100 | 27629 | 27674 |
| r3 | 108 | 7 | sqlite_default / B / Skel+10 serial-perpage | M=10 | 3202 | 3218 |
| r3 | 108 | 8 | sqlite_default / B / Skel+10 serial-perpage | M=20 | 5931 | 5962 |
| r3 | 108 | 9 | sqlite_default / B / Skel+10 serial-perpage | M=50 | 13983 | 14119 |
| r3 | 108 | 10 | sqlite_default / B / Skel+10 serial-perpage | M=100 | 27460 | 27506 |
| r3 | 109 | 7 | sqlite_default / B / Skel+10 serial-chunked | M=10 | 3199 | 3214 |
| r3 | 109 | 8 | sqlite_default / B / Skel+10 serial-chunked | M=20 | 5928 | 5958 |
| r3 | 109 | 9 | sqlite_default / B / Skel+10 serial-chunked | M=50 | 13980 | 14116 |
| r3 | 109 | 10 | sqlite_default / B / Skel+10 serial-chunked | M=100 | 27457 | 27503 |
| r3 | 110 | 7 | sqlite_default / B / Skel+10 overlap@lo | M=10 | 3098 | 3115 |
| r3 | 110 | 8 | sqlite_default / B / Skel+10 overlap@lo | M=20 | 5828 | 5859 |
| r3 | 110 | 9 | sqlite_default / B / Skel+10 overlap@lo | M=50 | 13880 | 14015 |
| r3 | 110 | 10 | sqlite_default / B / Skel+10 overlap@lo | M=100 | 27358 | 27405 |
| r3 | 116 | 7 | sqlite_default / B / Dump-N serial-perpage | M=10 | 3200 | 3216 |
| r3 | 116 | 8 | sqlite_default / B / Dump-N serial-perpage | M=20 | 5930 | 5960 |
| r3 | 116 | 9 | sqlite_default / B / Dump-N serial-perpage | M=50 | 13982 | 14117 |
| r3 | 116 | 10 | sqlite_default / B / Dump-N serial-perpage | M=100 | 27460 | 27505 |
| r3 | 117 | 7 | sqlite_default / B / Dump-N serial-chunked | M=10 | 3202 | 3217 |
| r3 | 117 | 8 | sqlite_default / B / Dump-N serial-chunked | M=20 | 5931 | 5962 |
| r3 | 117 | 9 | sqlite_default / B / Dump-N serial-chunked | M=50 | 13983 | 14119 |
| r3 | 117 | 10 | sqlite_default / B / Dump-N serial-chunked | M=100 | 27460 | 27506 |
| r3 | 118 | 7 | sqlite_default / B / Dump-N overlap@lo | M=10 | 3098 | 3115 |
| r3 | 118 | 8 | sqlite_default / B / Dump-N overlap@lo | M=20 | 5828 | 5859 |
| r3 | 118 | 9 | sqlite_default / B / Dump-N overlap@lo | M=50 | 13880 | 14015 |
| r3 | 118 | 10 | sqlite_default / B / Dump-N overlap@lo | M=100 | 27358 | 27405 |
| r3 | 121 | 7 | sqlite_default / B / Dump hybrid@hi | M=10 | 3186 | 3203 |
| r3 | 121 | 8 | sqlite_default / B / Dump hybrid@hi | M=20 | 5916 | 5947 |
| r3 | 121 | 9 | sqlite_default / B / Dump hybrid@hi | M=50 | 14086 | 14103 |
| r3 | 121 | 10 | sqlite_default / B / Dump hybrid@hi | M=100 | 27716 | 27762 |
| r3 | 144 | 5 | harness / A / baseline / Skel serial-perpage | M=1 | decrease | undetermined |
| r3 | 144 | 12 | harness / A / baseline / Skel serial-perpage | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 1/1/1 | 1/1/2 |
| r3 | 145 | 5 | harness / A / baseline / Skel serial-chunked | M=1 | decrease | undetermined |
| r3 | 145 | 12 | harness / A / baseline / Skel serial-chunked | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 1/1/1 | 1/1/2 |
| r3 | 146 | 12 | harness / A / baseline / Skel overlap | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | bracket lo 1/1/1, hi >100/>100/>100 | bracket lo 1/1/2, hi >100/>100/>100 |
| r3 | 147 | 5 | harness / A / baseline / Skel+10 serial-perpage | M=1 | decrease | undetermined |
| r3 | 147 | 12 | harness / A / baseline / Skel+10 serial-perpage | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 1/1/1 | 1/1/2 |
| r3 | 148 | 5 | harness / A / baseline / Skel+10 serial-chunked | M=1 | decrease | undetermined |
| r3 | 148 | 12 | harness / A / baseline / Skel+10 serial-chunked | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 1/1/1 | 1/1/2 |
| r3 | 149 | 12 | harness / A / baseline / Skel+10 overlap | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | bracket lo 1/1/1, hi >100/>100/>100 | bracket lo 1/1/2, hi >100/>100/>100 |
| r3 | 153 | 5 | harness / A / baseline / Dump-N serial-perpage | M=1 | decrease | undetermined |
| r3 | 153 | 12 | harness / A / baseline / Dump-N serial-perpage | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 1/1/1 | 1/1/2 |
| r3 | 154 | 5 | harness / A / baseline / Dump-N serial-chunked | M=1 | decrease | undetermined |
| r3 | 154 | 12 | harness / A / baseline / Dump-N serial-chunked | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 1/1/1 | 1/1/2 |
| r3 | 155 | 12 | harness / A / baseline / Dump-N overlap | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | bracket lo 1/1/1, hi >100/>100/>100 | bracket lo 1/1/2, hi >100/>100/>100 |
| r3 | 156 | 5 | harness / A / baseline / Dump hybrid | M=1 | decrease | undetermined (model) |
| r3 | 156 | 12 | harness / A / baseline / Dump hybrid | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | bracket lo 1/1/1, hi 1/1/1 | bracket lo 1/1/1, hi 1/1/2 |
| r3 | 162 | 12 | harness / A / Skel serial-perpage / Dump serial-perpage | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 28/32/49 | 28/32/48 |
| r3 | 163 | 12 | harness / A / Skel serial-perpage / Dump serial-chunked | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 7/9/14 | 7/9/12 |
| r3 | 187 | 12 | harness / B / Skel serial-perpage / Dump serial-perpage | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 22/28/39 | 22/28/38 |
| r3 | 219 | 5 | sqlite_default / A / baseline / Skel serial-perpage | M=1 | undetermined (model) | undetermined |
| r3 | 219 | 12 | sqlite_default / A / baseline / Skel serial-perpage | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 1/1/1 | 1/1/2 |
| r3 | 220 | 5 | sqlite_default / A / baseline / Skel serial-chunked | M=1 | undetermined (model) | undetermined |
| r3 | 220 | 12 | sqlite_default / A / baseline / Skel serial-chunked | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 1/1/1 | 1/1/2 |
| r3 | 221 | 12 | sqlite_default / A / baseline / Skel overlap | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | bracket lo 1/1/1, hi >100/>100/>100 | bracket lo 1/1/2, hi >100/>100/>100 |
| r3 | 222 | 5 | sqlite_default / A / baseline / Skel+10 serial-perpage | M=1 | undetermined (model) | undetermined |
| r3 | 222 | 6 | sqlite_default / A / baseline / Skel+10 serial-perpage | M=2 | decrease | undetermined (model) |
| r3 | 222 | 12 | sqlite_default / A / baseline / Skel+10 serial-perpage | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 1/1/1 | 1/1/2 |
| r3 | 223 | 5 | sqlite_default / A / baseline / Skel+10 serial-chunked | M=1 | undetermined (model) | undetermined |
| r3 | 223 | 6 | sqlite_default / A / baseline / Skel+10 serial-chunked | M=2 | decrease | undetermined (model) |
| r3 | 223 | 12 | sqlite_default / A / baseline / Skel+10 serial-chunked | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 1/1/1 | 1/1/2 |
| r3 | 224 | 12 | sqlite_default / A / baseline / Skel+10 overlap | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | bracket lo 1/1/1, hi >100/>100/>100 | bracket lo 1/1/2, hi >100/>100/>100 |
| r3 | 228 | 5 | sqlite_default / A / baseline / Dump-N serial-perpage | M=1 | undetermined (model) | undetermined |
| r3 | 228 | 6 | sqlite_default / A / baseline / Dump-N serial-perpage | M=2 | decrease | undetermined (model) |
| r3 | 228 | 12 | sqlite_default / A / baseline / Dump-N serial-perpage | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 1/1/1 | 1/1/2 |
| r3 | 229 | 5 | sqlite_default / A / baseline / Dump-N serial-chunked | M=1 | undetermined (model) | undetermined |
| r3 | 229 | 6 | sqlite_default / A / baseline / Dump-N serial-chunked | M=2 | decrease | undetermined (model) |
| r3 | 229 | 12 | sqlite_default / A / baseline / Dump-N serial-chunked | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 1/1/1 | 1/1/2 |
| r3 | 230 | 12 | sqlite_default / A / baseline / Dump-N overlap | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | bracket lo 1/1/1, hi >100/>100/>100 | bracket lo 1/1/2, hi >100/>100/>100 |
| r3 | 231 | 12 | sqlite_default / A / baseline / Dump hybrid | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | bracket lo 1/1/1, hi 1/1/1 | bracket lo 1/1/1, hi 1/1/2 |
| r3 | 237 | 12 | sqlite_default / A / Skel serial-perpage / Dump serial-perpage | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 11/28/89 | 11/28/88 |
| r3 | 238 | 12 | sqlite_default / A / Skel serial-perpage / Dump serial-chunked | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 3/8/25 | 3/8/24 |
| r3 | 262 | 12 | sqlite_default / B / Skel serial-perpage / Dump serial-perpage | crossover M (min/med/max over seeds and scales, '>100' = none; bracketed arms give both ends) | 10/25/66 | 10/25/65 |

## 檢查方式（`model/test_costmodel_merge.py`）

- 合併測試逐格比對 r3、r2 的輸出與 reference：不同的格必須剛好是上表的格，原值與新值都要相同；把上表的格改回原值後，輸出必須和 reference 逐位元相同。
- 把這條規則改回原本的填法後，r3、r2 的輸出必須和 reference 逐位元相同（確認上表的格都是這條規則造成的，沒有別的來源）。
- `cold_reads()` 的件數和 r3 的 `misses()` 比對：套用本規則的 oracle 必須在 450 個重播（3 個 workload × 10 個 seed × 5 種駐留集合 × 3 種頁規則，完整 trace）上全部相同；原本的 oracle 只允許在有 hdr1 事件的重播上不同，`page` 規則下不允許不同。2026-12-12 的結果：270 個重播有 hdr1 事件，其中 102 個和原本的 oracle 不同。
- `model/costmodel_insample.out`（in-sample 診斷）在這條規則下重新產生並 commit；它只是診斷，不回饋到任何參數。
