> **DRAFT. 不算登記。** 這份草稿放在 `prereg/drafts/`，可以修改。登記時把這個方框之後的全文另存為 `prereg/R2a.md` 並 commit，之後不再修改。`build.sh r2` 只認 `prereg/R2*.md`。

# R2a：AWS Lambda 上，資料留在 deployment package（squashfs）時各 prefetch 計畫的 end-to-end 成本

> 起草：2026-12-05；登記版改寫：2026-12-21。DB `pipeline/preparation/layout_rewriter/runs/test.db`（sha256 `2504a6b15f4b202b11234549ab1d46e22eb808e0b03a5731236083122237fdd1`，107,851,776 B）。
> 本檔 commit 之後才能跑。commit 時以下前提都已成立：
> 1. #4 cost model 對 Lambda 的預測已 commit（r4-predictions 的 17927e6，`predictions/heldout.json` 與 `predictions/summary.txt`，規則見 a4ab08f 的 `prereg/R4-amend1.md`）。CLAUDE.md：Lambda 是 #4 的 held-out 平台。
> 2. fsdiag 的結果已寫進〈fsdiag 決定的事〉。
> 3. 標了「待 PI 定」的項目都已決定（2026-12-19）。
> 4. #3 的 dispatch mode 已移植進 R2 handler，driver 依〈組別〉排出全部 arm（handler 見下面的 commit）。
>
> PI 在 2026-12-21 決定：R2a 與 R2b 的登記和工作站的 final batch 分開，Lambda 的計時 batch 可以先跑。

## 要跑的程式（釘住的 commit）

R2_HANDLER_COMMIT=5bf0ec095d1ee0cfb0268978bf3645bd0301e949

計時 batch 只用這個 commit 的 handler 與 driver：
- `deployment/lambda/r2/`，包括 `handler.py`、`deliver.c`、`driver.py`、`make_bundle.py`、`lead_grid.json`、`build.sh`、`build_gate.py`、`lambda.conf`、`deploy.sh`；
- `deployment/openwhisk/action/` 裡 handler 用到的 `sqlite_bridge.py`、`oracle.py`、`residency.py`。

`build.sh r2` 先跑 `build_gate.py`。以下任一條不成立就拒絕打包：
- HEAD 的 `predictions/heldout.json` 有 #4 的 Lambda 預測，而且與 `lead_grid.json` 標示的來源 commit（17927e6）是同一個檔案；
- HEAD 有已登記的 `prereg/R2*.md`，而且它們合起來只寫了一個 `R2_HANDLER_COMMIT`；
- 打包會讀或複製進 build/ 的每個檔案（handler、`deliver.c`、`make_bundle.py`、`build.sh`、`build_gate.py`、`driver.py`、`lead_grid.json`、`lambda.conf`、`deploy.sh`，以及 handler 用到的三個 OpenWhisk 檔），在工作目錄裡的位元組都與這個 commit 相同。比對的是位元組，不是 `git status`。

打包之後、壓縮之前，`build_gate.py --stage` 再確認三件事：staged 的程式碼、bundle 記錄的每個來源檔（hotset、workload、`classify_before.csv`）與 test.db，都等於這個 commit 的內容。

打包出的 `MANIFEST.txt` 記下 HEAD、這個 commit 與每個檔案的 sha256。driver 開跑前比對每個函式部署的 `CodeSha256` 與這次打包的 `r2.zip`，不一致就不跑，並把它寫進每一列。

## 要回答的問題（只有這一個）

AWS Lambda 上，函式在 init 時開好 SQLite handle，資料庫留在 deployment package（Lambda 用唯讀 squashfs 提供），環境是全新的。在這個環境的第一個 request 裡，各 prefetch 計畫相對於不送 hint 的 baseline，讓前 M 個 query 的 end-to-end latency 改變多少？計畫包括 Table 2 的 `Skel`、`Skel+10`、`Dump-N`、`Dump`，以及 #3 的送法。

/tmp 的版本是另一個問題，另外登記在 R2b。

## 為什麼要問（審稿意見）

論文的動機是 Lambda 上的 miss 很貴，但所有 end-to-end 結果都在 NVMe 工作站上量。審稿人質疑結論能不能搬到 Lambda。squashfs 讓這個問題更尖銳：一次 cold read 會解壓整個 block，所以 page 層級的選擇可能失去意義。

## state 的定義

一個量測點就是一個 execution environment。driver 把點的參數寫進函式的 `R2_POINT` 環境變數，Lambda 因此開新環境，driver 再以該點的 `point_id` invoke 一次。handler 只量該環境的第一個 invocation（`fresh_environment`）。

這個 state 和工作站的 cold state **不完全相同**，差別要在論文寫明：
- init 開 handle 並 `sqlite3_prepare_v2`，會讀 page 1 與 schema 頁。在 squashfs 上，這會把它們所在的整個 block 解壓進 page cache。fsdiag 量到 block 是 128 KB，所以 block 0 涵蓋 page 1 到 32，包含 root（page 2）與另外兩個 index root（page 3、4）。所以 root 在第一個 request 之前已經熱了，工作站上則是冷的。
- 這是任何在 init 開 handle 的函式都會遇到的真實 state，也是 Lambda 文件建議的寫法。handler 記錄 init 期間的 `read_bytes`，作為 init 碰到多少資料的直接證據。

## 組別

每個點都是 handler 的 dispatch-plan point（`dispatch` 為 `plan`），由 `driver.py schedule` 產生。

**arm**（與 #4 對 Lambda 預測的 14 個計畫相同；送 hint 的方式見下面的系統呼叫一段）：

| arm | 前景（request thread） | 背景（helper thread） |
|---|---|---|
| `Skel serial-perpage` | `Skel`，逐頁 | 無 |
| `Skel+10 serial-perpage` | `Skel+10`，逐頁 | 無 |
| `Dump-N serial-perpage` | `Dump-N`，逐頁 | 無 |
| `Dump serial-perpage` | `Dump`，逐頁 | 無 |
| `Dump serial-chunked` | `Dump`，chunked | 無 |
| `Dump hybrid` | `Skel`，逐頁 | `Dump` 減 `Skel`，chunked，request 開始時送（L = 0） |
| `Dump lead@L` | 無 | `Dump`，chunked，提前 L |
| `Skel lead@L` | 無 | `Skel`，chunked，提前 L |

- 頁集合：用 unified_v7 凍結的 hotset。`Dump-N` 在 A、B 為 `2f_top28`，在 C 為 `2f_top14`。由 `make_bundle.py` 打包，並記下每個來源檔的 sha256。
- baseline 是不送任何 hint 的 plan point。
- chunked 是相鄰頁合成一段，每段最多 32 頁（`chunk_pages` = 32）。兩個平台都是 32，Lambda 上 128 頁以內無上限（HC1）。依據是 `prereg/HC1-amend1.md`（32 頁等於一個 squashfs block、兩個平台同一個 plan 定義、落在 #4 已校準的 c_dispatch 範圍內）與 `results/20261212-1f9096479050-163031abaf6c/`。
- workload：A（Scattered-Zipf-100K）、B（Uniform-100K）、C（Tail-Mixed），seed 1 到 10。query 是各 trace 的前 100 個 op，oracle digest 在 bundle 裡。
- **M 軸**：M ∈ {1, 10, 100}。每個點只 invoke 一次，handler 依序執行前 100 個 query（`m` = 100），M = 1、10、100 的值都取自同一個 invocation。
- 記憶體：128 MB 與 256 MB，各一個函式。
- pragma：
  - `harness`：`cache_size=0`、`mmap_size` = 檔案大小。
  - `sqlite_default`：`mmap_size=0`，不設 `cache_size`，同 R1a 的 B 組。

  依 PI 決定 A，兩者都報，而且在同一個 batch 裡輪流跑。PI 在 2026-12-18 確認 Lambda 上兩種設定都跑，前提是費用在預算內（CLAUDE.md Decisions 第 8 項），費用見〈Lambda 計時 batch 的費用估算〉。#4 對兩種設定各寫了一份預測。
- **Lambda 的 L 網格**（Decisions 第 3 項；2026-12-20 選定規則 B）：
  - 來源：`predictions/summary.txt` 裡每個 plan 預測的送出時間 t_deliver，是一個區間 [lo, hi]（17927e6）。
  - 規則：hi/lo < 2 時只取 hi，L ∈ {0, 0.5, 1, 2} × hi。否則兩端合併，L ∈ {0} ∪ {0.5, 1, 2} × lo ∪ {0.5, 1, 2} × hi。
  - 理由：只用一端時，網格要同時有一點低於送出時間的下界、一點高於上界，條件是 0.5 × hi < lo，也就是 hi/lo < 2。區間更寬時，任何單一端都可能讓網格整個落在轉折的同一側。
  - 數值由 `prereg/design/r2_lead_grid.py` 算出，寫在 `deployment/lambda/r2/lead_grid.json` 與 `prereg/design/r2_lead_grid.out` 的 B 欄。算法不因任何 Lambda 量測改變。
  - 送出方式：L = 0 是 overlap，helper 在 request 開始時才送。L > 0 由 helper 在 init 期間送，init 在 helper 送出第一個 hint 之後再等 L（`bg_lead_us` = L × 1000，取整數 µs）。
  - 最大的 L 是 5.292 s，低於 on-demand 的 init 上限 10 s。
  - 工作站的網格 {0, 0.04, 0.2, 2, 5} ms 不搬到 Lambda，因為 squashfs 上送 hint 要同步解壓，送出時間的尺度不同。
  - 分析以 handler 記錄的實際提前量 `lead_actual_us` 為準。

  package 的值（ms）：

  | 記憶體/workload/plan | t_deliver [lo, hi] | L |
  |---|---|---|
  | m128/A/Dump | [2609.713, 2642.229] | 0, 1321.114, 2642.229, 5284.458 |
  | m128/A/Skel | [209.941, 228.389] | 0, 114.195, 228.389, 456.778 |
  | m128/B/Dump | [2613.515, 2646.048] | 0, 1323.024, 2646.048, 5292.097 |
  | m128/B/Skel | [209.941, 228.389] | 0, 114.195, 228.389, 456.778 |
  | m128/C/Dump | [255.733, 275.426] | 0, 137.713, 275.426, 550.852 |
  | m128/C/Skel | [0.922, 19.108] | 0, 0.461, 0.922, 1.844, 9.554, 19.108, 38.216 |
  | m256/A/Dump | [126.393, 2642.229] | 0, 63.196, 126.393, 252.786, 1321.114, 2642.229, 5284.458 |
  | m256/A/Skel | [10.841, 228.389] | 0, 5.42, 10.841, 21.681, 114.195, 228.389, 456.778 |
  | m256/B/Dump | [126.575, 2646.048] | 0, 63.287, 126.575, 253.149, 1323.024, 2646.048, 5292.097 |
  | m256/B/Skel | [10.841, 228.389] | 0, 5.42, 10.841, 21.681, 114.195, 228.389, 456.778 |
  | m256/C/Dump | [13.193, 275.426] | 0, 6.597, 13.193, 26.387, 137.713, 275.426, 550.852 |
  | m256/C/Skel | [0.922, 19.108] | 0, 0.461, 0.922, 1.844, 9.554, 19.108, 38.216 |

- **送 hint 的系統呼叫**：
  - 工作站用 `posix_fadvise(POSIX_FADV_WILLNEED)`（r3-overlap 的 `benchmark_harness.c` 的 `plan_issue`；`warmer.c`）。
  - Lambda 用 `madvise(MADV_WILLNEED)`，對象是 mmap 的 mapping，迴圈用 C 寫（`deployment/lambda/r2/deliver.c`）。helper 的開始與結束是它的第一個與最後一個 hint，也在 C 裡計時。
  - c_dispatch 兩個平台分別校準：工作站的值來自 `prereg/R4-calib.md`，Lambda 的值來自 #4 的 amend6（`prereg/R4-calib-amend6.md`）。論文描述送法時，要寫明兩個平台的系統呼叫。
- **與 #3 的關係**：
  - 「同一個 build、同一個 batch」以平台為單位。這個 Lambda batch 讓 #3 的 dispatch mode、各策略與兩種 baseline 設定輪流跑，其中包括在 init 期間由另一個 thread 送 hint 的 mode（lead arm）。
  - 依 PI 2026-12-21 的決定，它可以早於工作站的 final batch。
  - #3 的分析由 #3 自己的 prereg 登記，不在本檔判定範圍。

## 指標

**主要指標**：每一對的相對變化 R(M) = (T_M(計畫) − T_M(baseline)) / T_M(baseline)。T_M 是 handler 的 `t_end_us[M−1]`，從 request 開始（t0）到第 M 個 query 結束。它包含前景的 delivery、前 M 個 query，以及其間的一切。M = 1 時，T_1 等於前景 delivery 加 first query，也就是原本的 e2e_warm。init 不在計時範圍內，計時邊界與 `deployment/openwhisk/PROTOCOL.md` 相同。

聚合照 PROTOCOL.md §6b 與 CLAUDE.md，分析單位是 workload instance（seed）：
1. 先算每一對的 R(M)。
2. 同一個 instance 內，取 3 個 rep 的中位數。
3. 對 10 個 instance 等權平均。

95% CI 用 percentile bootstrap，以 seed 為單位（n = 10）重抽 10,000 次，亂數種子 20261221。

**與 PROTOCOL.md §7 的偏差（事先宣告）**：
- §7 要求策略與 baseline 在同一個 warm-process session 裡配對，跨 session 的比較只當 sensitivity analysis。
- R2 的每個點都是一個新環境，所以每一對都跨 session。這是 state 定義的一部分，不是事故。
- 兩臂在同一個函式上、排程上相鄰，順序 AB/BA 平衡。
- 環境之間的差異（例如落在不同主機）進入每一對的變異，由 seed 層級的 bootstrap 吸收。

**次要指標（只描述，不判定）**：
- **invocation 層級**：每一對的 client round trip（`client_rtt_us`）差與 REPORT `Duration` 差，以及主要指標的效果占 baseline 中位 round trip 的比例。這回答「呼叫端看到的 overhead 以 ms 計，200 µs 有沒有意義」。client 是與函式同一個區域（ap-southeast-2）的 EC2，driver 直接呼叫 Lambda 的 Invoke API，不經過 API Gateway，所以 `client_rtt_us` 是區域內的 round trip：不含使用者到 AWS 的網路，也不含 API Gateway。論文引用它時要寫明這一點。
- **REPORT 的 `Init Duration`**：分布。lead arm 的 init 包含提前量的等待。
- **lead arm 的實際提前量 `lead_actual_us`**：與登記的 L 並列。
- **hint list 建立時間（c_init，描述值，不進判定）**：
  - R2 handler 在 init 期間用自己的計時器，把載入 plan 分成三段分開記錄：
    - `bundle_read_us`：讀取 bundle.json，含 sha256。
    - `bundle_parse_us`：parse bundle 與 point。
    - `hint_build_us`：建 hint list。
  - 只有 `hint_build_us` 是 c_init，只算 plan 真正需要的部分：每個 set 的 offsets 算一次、邊界檢查（含確認 offset 是整數）、建 Hints。邊界檢查與 Hints 共用同一份 offsets。
  - 讀取和 parse 是 harness 的副產品：測試用的 bundle 含所有 workload 和 seed 的 plan 與查詢，baseline 也要讀和 parse，所以不算 plan 的成本。
  - 下面這些都不在三段之內：切 M 軸的查詢、`first_query` 的查找、`/proc/self/io` 的讀取、MANIFEST 雜湊、資料庫準備、開 SQLite handle。
  - 不用 REPORT 的 `Init Duration`，因為它也包含 runtime 本身的啟動時間。
  - 定義依 #4 規格第十五版 §5（main 的 `notes/costmodel-spec.md`，commit 7516ae1）。
  - `init_us` 仍是整個 init，不是 c_init。它另含資料庫準備、開 SQLite handle、init 模式的 helper 與提前量等待。
  - 工作站的 warmer 在計時區段內讀頁面清單，兩個平台計時區段的邊界畫法不同，論文要寫明（規格第十五版 §5）。
- **機制檢查**：`request_read_bytes`，從 t0 到第 100 個 query 結束的 device I/O 位元組數，不是時間。plan point 沒有把 delivery 與 query 的讀取分開記錄。所以回報的是每一對兩點的差，配合 fsdiag 量到的壓縮後 block 大小（82 到 98 KB），換算計畫在整個 request 上多解壓了幾個 block，對照下面的 block 數。

## 預測（先於資料寫下，不用任何 Lambda latency）

依據三件不需要計時的事實：
1. **`prereg/design/squashfs_blocks.out`**：block 為 128 KB（fsdiag 實測）時：
   - A、B：`Skel` 18 頁落在 13 個 block，`Skel+10` 落在 20 到 23 個，`Dump-N` 落在 22 到 27 個，`Dump` 約 4,400 頁落在 139 到 140 個。
   - C：`Skel` 落在 2 個，`Skel+10` 與 `Dump-N` 落在 4 個，`Dump` 落在 15 到 16 個。
2. **Linux v5.10 upstream 原始碼**：
   - squashfs 只有 `.readpage`，沒有 readahead（`fs/squashfs/file.c:498`）。
   - 所以 `MADV_WILLNEED` 走 `read_pages`，逐頁呼叫 `readpage`（`mm/readahead.c:144`）。
   - `squashfs_readpage_block` 會把整個 block 填進 page cache，並用 `submit_bio_wait` 同步等 I/O，再在呼叫者的 context 解壓（`fs/squashfs/block.c:119`）。
   - Lambda 的 kernel 是 Amazon 的 5.10 分支，這一點已用 fsdiag 的 `uname` 與 Amazon 原始碼確認（見〈fsdiag 決定的事〉）。
3. **`prereg/design/r2_block_model.out`**：走 items 表的 B-tree，求出每個 first query 的路徑（三層：root、第二層 interior、leaf）。扣掉 init 開 handle 時已讀進來的 page 1 所在 block，算出 request path 上要解壓的冷 block 數。

推論（128 KB block，模型的 min 到 max）：

| workload | baseline | `Skel` | `Skel+10` | `Dump-N` | `Dump` |
|---|---|---|---|---|---|
| A、B | 1 到 2 | 12 到 13（delivery 12，first query 0 到 1） | 20 到 23 | 22 到 26 | 138 到 139 |
| C | 2 | 2 | 3 到 4 | 3 到 4 | 14 到 15 |

數字是 request path 上要解壓的冷 block 數。

**登記的方向預測只涵蓋 M = 1 與四個 serial-perpage arm。** 預測就是 `prereg/design/r2_block_model.py` 的輸出，不另作文字判斷。腳本的假設與分類方式：
- request path 上每個冷 block 成本相同，其他成本可略。
- 對每個 seed 算 R_pred = 計畫的冷 block 數 / baseline 的冷 block 數 − 1。
- 用下面判定表的同一個 margin 0.10 分類：
  - 10 個 seed 全部 > +0.10，為「增加」。
  - 全部 < −0.10，為「降低」。
  - 全部落在 ±0.10 內，為「margin 內」。
  - 其他為「未定」。

只登記類別。R_pred 是 block 比值，不是 latency。登記的是 `prereg/design/r2_block_model.out` 中標為 `registered`（128 KB，fsdiag 實測）的 12 列。block model 沒有記憶體與 pragma 這兩個輸入，所以兩種記憶體、兩種 pragma 用同一個預測：

| workload | `Skel` | `Skel+10` | `Dump-N` | `Dump` |
|---|---|---|---|---|
| A | 增加 | 增加 | 增加 | 增加 |
| B | 增加 | 增加 | 增加 | 增加 |
| C | margin 內 | 增加 | 增加 | 增加 |

- 「增加」對應判定表的「增加」（CI 下界 > +0.10），「margin 內」對應「等價」（CI 完全落在 ±0.10 內）。
- C 的 `Skel` 落在 margin 內，是因為它在 delivery 裡解壓的 block，正是 baseline 的查詢本來也要解壓的那兩個。
- 標為 `reference` 的 1 MB 列只作對照，不登記。

**沒有方向預測的格子**：`Dump serial-chunked`、`Dump hybrid`、lead arm，以及所有 M = 10、100 的格子。
- 它們照同一張判定表分類，與 #4 的 held-out 預測（`predictions/heldout.json` 的 dT 區間、best region、crossover M*）並列回報。
- R2a 對它們不登記方向。#4 的預測已經 commit，R2a 不另外產生。

**R_pred 沒有算進 hint 系統呼叫本身的成本。**
- 模型只數冷 block，不算每頁一次 `MADV_WILLNEED` 的呼叫與 page cache 查找。
- `Dump` 有約 4,400 頁，這部分成本隨頁數增加，所以 `Dump` 實際增加的幅度可能比 R_pred 大，但方向不變。
- 這也是只登記方向、不登記 R_pred 數值的另一個理由。

**機制假設 H-sync（依原始碼，不是量測）**：在 squashfs 上，`MADV_WILLNEED` 在呼叫者的 context 裡同步解壓 plan 的每個冷 block，所以解壓成本落在前景的 delivery 裡。檢驗方式是 hint 呼叫本身的計時，在 Lambda batch 裡、只用 package storage、M = 1 的部分。plan point 沒有分開記錄 delivery 與 first query 的讀取位元組，所以兩個分母都用 block 數（`prereg/design/r2_block_model.out` 與 `squashfs_blocks.out`，同一個 seed 的值）：
- c_q 為 baseline 點的 `query_step_us[0]`（first query 的 `sqlite3_step`）除以 baseline 的 first query 要解壓的冷 block 數；冷 block 數為 0 的 seed 不計。
- c_d 為 `Skel`、`Skel+10`、`Dump-N`、`Dump` serial-perpage 點的 `fg_deliver_us` 除以該計畫在 delivery 裡要解壓的冷 block 數；冷 block 數為 0 的 seed 不計。
- 兩者各取同一記憶體大小、同一 pragma 內的中位數。判定：
  - c_d / c_q ≥ 0.5：同步，H-sync 成立。
  - c_d / c_q ≤ 0.1：解壓不在呼叫裡，H-sync 不成立。
  - 其他：未定。
- H-sync 不成立時，主要預測的理由要重新檢討，但判定照登記的規則做，不因此改規則。

這個預測若成立，代表論文的主結論不能直接搬到 squashfs 上的 Lambda。

## fsdiag 決定的事（來源 `results/20261207-ccf5b168b104-56693e0f7336/fsdiag_m128.json`、`fsdiag_m256.json`）

fsdiag 在 2026-12-07 以 commit `ccf5b16` 的 package 執行，兩個函式部署的 CodeSha256 都等於打包值（`results/20261207-ccf5b168b104-56693e0f7336/codesha_r2.txt`）。它不記錄任何時間。

- **block 大小是 128 KB。**
  - `statvfs('/var/task').f_bsize` = 131072。
  - span 探測：冷讀一個區段開頭之後，+4、+60、+124 KB 都由記憶體供應，+132 KB 以上全部 miss，兩種記憶體大小都一樣。
- **`read_bytes` 可用。**
  - `/var/task` 與 /tmp 的 `controls.usable` 都為真。
  - 在 squashfs 上一次冷讀扣 82 到 98 KB，等於一個 128 KB block 壓縮後的大小。在 ext4 上扣 4 KB。
- **kernel 是 `5.10.255-273-275.1133.amzn2.x86_64.microvm`。**
  - Amazon 的 `amazon-5.10.y/master`（5.10.274）的 squashfs 仍只有 `.readpage`（`fs/squashfs/file.c:498`），readpage 段落與 upstream v5.10 逐行相同。
  - `squashfs_readpage_block` 仍以 `grab_cache_page_nowait` 填滿整個 block（`fs/squashfs/file_direct.c:61`），`block.c:119` 仍是 `submit_bio_wait`。
  - `fs/squashfs/` 自 5.10 以來的 commit 沒有 readahead 的 backport。
  - 所以 H-sync 的原始碼依據在 Lambda 的 kernel 上同樣成立。
- **WILLNEED 填到提示頁以外，不跨 block。**
  - 只對區段第 0 頁下 hint，+4 KB 那頁隨即在記憶體裡，+132 KB 與 +1020 KB 是 miss。
  - willneed 探測沒有測 +124 KB，所以「填滿整個 block」是由 span 探測（同一條 readpage 路徑）推得，不是 willneed 探測直接量到。
- **DONTNEED 在 squashfs 上有效。** 讀完一個 1 MB 區段再 DONTNEED，探測是 miss，control 組是 hit。
- **mincore 仍是 EPERM。** C delivery library 在 Lambda 上載入，4 頁 hint 全被接受。

## 與 #4 的分工

R2a 只判定方向：每一格是增加、降低、落在 margin 內，還是未定，依據是下面的判定表。登記的方向預測見上。

#4 的 cost model 另外預測 dT 的大小、各計畫落在哪個 region，以及 crossover M*。這些預測已在 17927e6 commit。R2a 在結果回報中引用它們，與實測並列。#4 的預測對不對，由 #4 自己的 prereg（`prereg/R4-amend1.md`）判定，不在本檔範圍。

## 樣本、執行與有效性

- **排程**：`driver.py schedule SCHEDULE.json`，在第一個 invocation 之前存檔，與 R2b 共用一份。
  - 參數寫死在釘住的 driver 裡（`REGISTERED`）：seed 20261221、R = 3、函式前綴 `r2`、storage package 與 tmp、`tmp_cold` 為 `dontneed`。L 網格是同一個 commit 的 `lead_grid.json`，排程檔記下它的 sha256。
  - `driver.py run` 在任何 AWS 呼叫之前重算這份排程，與檔案逐點比對，不一致就不跑。
  - 每個 (函式, workload, arm, pragma, rep) 裡，10 個 seed 剛好一半先跑 baseline，一半先跑計畫。
  - pair 以 seeded shuffle 排序，兩臂相鄰，兩點只差在 label、plan 與 point_id。
  - driver 中斷後從下一個未跑的點續跑，所以一對的兩點可能隔著中斷。這樣的對照樣使用，每一列記下開始的 UTC 時間（`utc_start`），回報時列出隔著中斷的對數。
- **rep 數 R = 3（2026-12-19 定）**。分析單位是 workload instance（seed），每個 instance 內取 3 個 rep 的中位數，rep 不是獨立樣本。理由是每個點都在不同的環境，甚至不同的主機上，3 次的中位數比單次穩定。
- **點數**：
  - R2a（package）：12,600 點，6,300 對。
  - R2b（/tmp）：14,400 點。
  - 合計 27,000 點，都經過 handler 的 `parse_point` 檢查（`tests/test_r2_driver.py`）。
  - R2a 的對數 = 每個 (pragma, seed, rep) 的 (2 種記憶體 × 3 個 workload × 6 個非 lead arm + package 的 69 個 L 值) × 2 種 pragma × 10 個 seed × 3 個 rep。
- **有效性**：driver 每一列的 `valid`。不過就作廢該點與它的整對，並回報各 arm 的作廢率。`valid` 要求：
  - handler 的 `measured_valid` 成立，其中包括：
    - `point_id` 與 bundle sha256 相符；
    - `fresh_environment`；
    - 每個 query 通過 oracle；
    - 每個 hint 呼叫都被接受；
    - helper 無錯誤結束；
    - lead arm 的實際提前量 ≥ 登記的 L；
    - L = 0 的 helper 在 t0 之後、第一個前景 hint 或第一個 query 之前被喚醒。
  - REPORT 有 `Init Duration`，這是 cold start 的平台端證據。
  - invoke 沒有重試（driver 的 client 設為不重試，`retry_attempts` 必須是 0）。
- **作廢的點不補跑。** 若某 arm 的作廢率超過 20%，該 arm 不判定，只描述，並回報原因。
- **身分**：
  - `make_bundle.py` 拒絕 sha256 不是上面那個值的 DB，也拒絕和 HEAD 不同的輸入檔。
  - handler、driver 與打包工具釘在〈要跑的程式〉的 commit。打包後，`build_gate.py --stage` 確認 staged 的程式碼、bundle 的每個來源檔與 test.db 都等於那個 commit 的內容（test.db 以 Git LFS pointer 的 oid 比對）。
- **driver 執行的地方**：driver 在 ap-southeast-2 的一台 EC2 上，用 tmux 執行。CloudShell 閒置 20 到 30 分鐘就會結束 session，撐不了整批，所以不用。
  - EC2 用 instance role 取得權限，權限只開這 4 個函式（`r2-package-m128`、`r2-package-m256`、`r2-tmp-m128`、`r2-tmp-m256`）的 `GetFunctionConfiguration`、`GetFunction`（waiter 用）、`UpdateFunctionConfiguration` 與 `InvokeFunction`。範本是 `deployment/lambda/r2/ec2-driver-policy.json`，不含帳號 ID。部署、刪除函式與其他 AWS 操作不在這個 role 裡。
  - driver 的輸出（OUT.jsonl）寫在 EC2 的本機磁碟，tmux 中斷後以同一個指令續跑（見上面的續跑規則）。跑完後把排程、OUT.jsonl、`MANIFEST.txt` 與 `CodeSha256` 複製回 `results/`。
  - EC2 的 instance type、AMI 與 driver 的 Python、boto3 版本記在結果目錄的 `env.txt`。
- **序列化**：所有量測都在 AWS 上。driver 一次只跑一個點，所以 `scripts/bench_lock.sh` 不適用。
- **有效樣本數**是 10（workload instance），不是 pair 數，也不是 rep 數。

## Lambda 計時 batch 的費用估算（2026-12-21，推估，不是量測）

R2a 與 R2b 在同一個 Lambda 計時 batch 裡交錯執行，費用一起估，共 27,000 點。每個點的實際秒數是 Lambda latency，在本檔 commit 之前不讀，所以下面把費用寫成「每點平均計費秒數」的函數，另外給一個由函式設定決定的上限。這個估算沒有用任何 Lambda latency。

**計費規則。**
- 2025-08-01 起，ZIP 套件加 managed runtime 的 on-demand 函式，INIT 階段也計入 billed duration（AWS Compute Blog）。所以每點的計費秒數是 init 加 invocation。lead arm 的 init 包含提前量的等待，最長 5.3 s。
- 單價：x86 每 GB-秒 $0.0000166667，每百萬 request $0.20。這是 US East (Ohio) 的單價，ap-southeast-2 的單價開跑前要在 AWS 的定價頁確認。
- 永久免費額度：每月 1M request、400,000 GB-秒。
- 兩種記憶體各占一半，平均 0.1875 GB。

**費用（USD，未扣免費額度；括號內是扣掉 400,000 GB-秒之後）。**

| 每點平均計費秒數 | 27,000 點 |
|---|---|
| 2 s | 0.17（0） |
| 5 s | 0.42（0） |
| 10 s | 0.84（0） |
| 30 s | 2.53（0） |
| 310 s（上限） | 26.16（19.49） |

- 上限的 310 s 是 on-demand 的 init 上限 10 s，加上函式 timeout 300 s（`lambda.conf` 的 `TIMEOUT_S`）。每個點都跑滿才會到這個值。
- 每點平均不超過 79 s 時，duration 全部落在免費額度內。
- request 費用：27,000 次，約 $0.005，也在免費額度內。
- 其他費用都很小：
  - CloudWatch Logs 的 REPORT 行，每點約 1 到 2 KB，約 27 到 54 MB；
  - S3 上的 zip；
  - `UpdateFunctionConfiguration`，不收費。
- 前提：同一個月沒有其他 Lambda 用量。fsdiag 與 HC1 的費用都在免費額度內。
- 開跑前要在 AWS 的定價頁確認 ap-southeast-2 的單價，並確認帳號的免費額度。2025-07-15 之後開的帳號，free plan 與 paid plan 的規則可能不同。
- EC2 的費用另計：一台小型 instance 跑完整批的時數（見下一節），以 ap-southeast-2 的 on-demand 單價計，開跑前確認。

## Lambda 計時 batch 的時間估算（2026-12-22，推估，不是量測）

這個估算沒有讀任何 Lambda latency。fsdiag 與 HC1 的紀錄刻意不存時間（`hintcap_ingest.py` 拒絕任何時間欄位），結果目錄裡也沒有 driver 的 log，所以沒有 driver 迴圈的牆鐘時間可以引用。下面是每個點的組成，各段的範圍是推估：

| 段落 | 依據 | 每點 |
|---|---|---|
| `UpdateFunctionConfiguration` 加 waiter | waiter `FunctionUpdatedV2` 每 1 s 以 `GetFunction` 查一次（botocore 的 `waiters-2.json`）；更新通常在幾秒內完成（推估） | 1 到 4 s |
| 冷啟動與 init | runtime 啟動、讀 bundle、開 handle；R2b 另外複製 103 MB 到 /tmp（推估） | 0.5 到 3 s |
| 提前量的等待 | 登記的 L 網格，全批合計 0.73 h（package 0.72 h，/tmp 0.01 h），由排程直接算出 | 平均 0.1 s |
| invoke | 前景 delivery 加 100 個 query 加區域內的網路；delivery 的尺度取 #4 已 commit 的 t_deliver 預測（最長約 2.6 s） | 0.1 到 3 s |
| **合計** | | **約 2 到 11 s** |

27,000 點依序跑，約 15 到 83 小時。

**用單一 driver（PI 2026-12-22）。** 計時 batch 用〈要跑的程式〉釘住的單一 driver 依序跑完 27,000 點，不拆成每個函式一個 driver。理由：
- 不改已釘住的 driver。拆成 4 個要改 driver、重新釘 commit、再過一次護欄第 4 條。
- driver 在 EC2 的 tmux 裡跑，無人看管也能跑完，中斷後以同一個指令續跑（〈樣本、執行與有效性〉）。
- 每一對的兩點在排程上相鄰（`driver.py schedule` 的 13,500 對全部相鄰），所以批次長短不影響配對，只影響一對的兩點有沒有隔著中斷，而隔著中斷的對數另外回報。

**整批時間的上界**（`timing_pilot.py estimate`），對登記排程的每一點加總四項：
- pilot 在該點記憶體大小實測的「update 加 waiter」的 p90。p90 取最近秩，即該大小有效列中第 ⌈0.9 n⌉ 小的值。128 MB 有 12,600 點，256 MB 有 14,400 點；
- 10 s，即 AWS on-demand init 的硬性上限，作為冷啟動加 R2 handler 自己 init（讀 bundle、parse、開 handle；R2b 另加複製 103 MB 到 /tmp）的上界。init 超過 10 s 的點沒有 REPORT 的 `Init Duration`，本來就作廢（〈樣本、執行與有效性〉的 `valid`）。這是上限，實際的 init 應該短得多。全排程合計 27,000 × 10 s = 75.0 h；
- 該點登記的 L（`bg_lead_us`），全排程合計 0.73 h；
- 該點的 invoke 時間，上界取 #4 對該點的 storage、記憶體與 workload 預測的 t_deliver 上端中最大的一個（`17927e6:predictions/summary.txt`，也是 `lead_grid.json` 的來源），全排程合計 6.38 h。

所以整批時間 ≤ 82.1 h + (12,600 × p90₁₂₈ + 14,400 × p90₂₅₆) / 3600。

**計時 pilot（驗證流程與估計時間，不做決策）。**
- pilot 用獨立的測試函式 `r2-timing-pilot`（`deployment/lambda/r2/pilot/`），handler 什麼都不做，不用 R2 的 handler、bundle 與 DB。128 MB 與 256 MB 各 30 個點，每點照正式流程：`UpdateFunctionConfiguration`、waiter、冷啟動加 invoke。只記錄 driver 迴圈三段的牆鐘時間（`update_s`、`waiter_s`、`invoke_s`），不要求 log tail，不讀 REPORT。只計入新環境、point id 相符、沒有 function error、沒有重試的點。
- pilot 在 ap-southeast-2 的 EC2 上用 tmux 跑，用 instance role 與只開這個測試函式的暫時權限。它驗證正式 batch 的執行流程（EC2、tmux、instance role、waiter），並給出上面公式裡的兩個 p90。跑完刪除測試函式與暫時權限（`pilot/RUNBOOK-timing-pilot.md`）。
- pilot 不影響本檔的任何內容，也不決定 driver 的數目。結果回報 PI，資料存進 `results/`。

## 判定規則

每個 (workload, arm, 記憶體, pragma, M) 分開判定。margin 用論文 portability 圖已經使用的 neutral band，|R| < 0.10。

| 結果 | 條件 |
|---|---|
| **降低** | CI 上界 < −0.10 |
| **增加** | CI 下界 > +0.10 |
| **等價** | CI 完全落在 (−0.10, +0.10) |
| **未定** | 其他情況。照實回報，不追加 run，由 PI 決定 |

lead arm 的每個 L 是一個 arm。

## 兩種結果各自對論文的影響

- **多數登記格符合上表的預測**：論文在 Lambda 上的建議要改寫。selection 的單位在 squashfs 上是 block，不是 page。資料留在 package 時，request path 上的 prefetch 有害，guidance 要指向 R2b（/tmp）或 init 期間的 prefetch（lead arm）。依護欄第 5 條，改寫範圍由 PI 決定。
- **A、B 上 `Skel` 或 `Skel+10`「降低」**：與預測相反。可能是 block 0 以外的解壓成本被 first query 的 dependent miss 蓋過，或者 Lambda 的 kernel 與 upstream 不同。先用機制檢查找原因，再寫進論文。
- **等價或未定**：照實寫出 CI，由 PI 決定。

## 完成條件（依護欄第 2 條：不寫結果方向）

- 排程的所有點都跑完，或作廢並記錄原因。
- 原始資料存在 `results/<date>-<git-sha>-<config-hash>/`，連同排程、`MANIFEST.txt` 與部署的 `CodeSha256`。
- 依上表判定每一格，連同作廢率、機制檢查與 #4 的預測一起回報。

## 範圍外

- 一個環境裡的第二個以後的 request（warm environment 的部分冷資料）。
- Provisioned concurrency 與 SnapStart（PI 決定：on-demand）。
- arm64。
