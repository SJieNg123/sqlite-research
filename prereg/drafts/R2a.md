> **DRAFT. 不算登記。** 這份草稿放在 `prereg/drafts/`，可以修改。登記時另存為 `prereg/R2a.md` 並 commit，之後不再修改。`build.sh r2` 只認 `prereg/R2*.md`。

# R2a：AWS Lambda 上，資料留在 deployment package（squashfs）時各 prefetch 策略的 end-to-end 成本

> **草稿，未登記。** 依護欄第 1 條，本檔 commit 之後才能跑。commit 前還有四個前提：(1) `predictions/` 裡 #4 cost model 對 Lambda 的預測已 commit（CLAUDE.md：Lambda 是 #4 的 held-out 平台）；(2) fsdiag 的結果已回來並寫進〈fsdiag 決定的事〉；(3) 標了「待 PI 定」的項目都已決定（2026-12-19 全部決定）；(4) #3 的 dispatch mode 已移植進 R2 handler（見〈組別〉）。
> 起草：2026-12-05。repo rev `89d7c16`；DB `pipeline/preparation/layout_rewriter/runs/test.db`（sha256 `2504a6b1…`，107,851,776 B）。

## 要回答的問題（只有這一個）

AWS Lambda 上，函式在 init 時開好 SQLite handle，資料庫留在 deployment package（Lambda 用唯讀 squashfs 提供），環境是全新的。這個環境的第一個 request 裡，Table 2 的各策略（`Skel`、`Skel+10`、`Dump-N`、`Dump`）相對於 no-prefetch baseline，讓 end-to-end latency（delivery 加 first query）改變多少？

/tmp 的版本是另一個問題，另外登記在 R2b。

## 為什麼要問（審稿意見）

論文的動機是 Lambda 上的 miss 很貴，但所有 end-to-end 結果都在 NVMe 工作站上量。審稿人質疑結論能不能搬到 Lambda。squashfs 讓這個問題更尖銳：一次 cold read 會解壓整個 block，所以 page 層級的選擇可能失去意義。

## state 的定義

一個量測點就是一個 execution environment。driver 把點的參數寫進函式的 `R2_POINT` 環境變數，Lambda 因此開新環境，driver 再以該點的 `point_id` invoke 一次。handler 只量該環境的第一個 invocation（`fresh_environment`）。

這個 state 和工作站的 cold state **不完全相同**，差別要在論文寫明：
- init 開 handle 並 `sqlite3_prepare_v2`，會讀 page 1 與 schema 頁。在 squashfs 上這會把它們所在的整個 block 解壓進 page cache。fsdiag 量到 block 是 128 KB，所以 block 0 涵蓋 page 1 到 32，包含 root（page 2）與另外兩個 index root（page 3、4）。所以 root 在第一個 request 之前已經熱了，工作站上則是冷的。
- 這是任何在 init 開 handle 的函式都會遇到的真實 state，也是 Lambda 文件建議的寫法。handler 記錄 init 期間的 `read_bytes`，作為 init 碰到多少資料的直接證據。

## 組別

- 策略：`baseline`、`Skel`（`2d`）、`Skel+10`（`2e_K10`）、`Dump-N`（A、B 為 `2f_top28`，C 為 `2f_top14`）、`Dump`（`2f_slru`），頁集合用 unified_v7 凍結的 hotset，由 `deployment/lambda/r2/make_bundle.py` 打包並記下每個來源檔的 sha256。
- workload：A（Scattered-Zipf-100K）、B（Uniform-100K）、C（Tail-Mixed），seed 1 到 10。first query 是各 trace 的第一個 op，oracle digest 在 bundle 裡。
- **M 軸**（2026-12-09 加入，依 #3 的 prereg `prereg/drafts/R3.md`，branch `r3-overlap`）：M ∈ {1, 10, 100}，定義為同一個 invocation 裡依序執行 trace 的前 M 個 query。主要指標的 e2e_warm 在 M > 1 時改為 `deliver_us` 加前 M 個 query 的總時間。M = 1 就是原本的 first query。
- 記憶體：128 MB 與 256 MB，各一個函式。
- pragma：`harness`（`cache_size=0`、`mmap_size`=檔案大小）與 `sqlite_default`（`mmap_size=0`，不設 `cache_size`，同 R1a 的 B 組）。依 PI 決定 A，兩者都報，而且在同一個 batch 裡輪流跑。PI 在 2026-12-18 確認 Lambda 上兩種設定都跑，前提是費用在預算內（main 的 CLAUDE.md Decisions 第 8 項）；費用見〈Lambda 計時 batch 的費用估算〉。#4 對兩種設定各寫一份預測。
- dispatch：`perpage_madvise`，逐頁 `MADV_WILLNEED`。迴圈用 C 寫（`deployment/lambda/r2/deliver.c`），與工作站的 `prefetch_runner.c` 相同。OpenWhisk 用的是 Python 迴圈，本機實測每頁約 0.8 µs，C 約 0.1 到 0.2 µs，`Dump` 的 4,416 頁會因此多出約 3 ms，所以這裡不沿用。
- **與 #3 的關係**：依 CLAUDE.md 的決定，「同一個 build、同一個 batch」以平台為單位。Lambda 的計時 batch 依 held-out 順序排在 #3 與 #4 之後，屆時 #3 的 dispatch mode 移植進 R2 handler，與各策略、兩種 baseline 設定在同一個 batch 輪流跑，其中包括在 init 期間由另一個 thread 送 hint 的 mode。R2 的資料取自那個 batch，目前的 build（只有 `perpage_madvise`）不會用來計時。#3 的分析由 #3 自己的 prereg 登記，不在本檔判定範圍。
- **Lambda 的 L 網格**（Decisions 第 3 項；2026-12-20 選定規則 B）：`predictions/` 裡每個 plan 預測的送出時間 t_deliver 是區間 [lo, hi]（r4-predictions 的 17927e6，`predictions/summary.txt` 的 t_deliver 一節）。hi/lo < 2 時只取 hi，L ∈ {0, 0.5, 1, 2} × hi；否則兩端合併，L ∈ {0} ∪ {0.5, 1, 2} × lo ∪ {0.5, 1, 2} × hi，每個 plan 最多 7 個 L。理由：只用一端時，{0.5, 1, 2} × hi 要同時有一點低於送出時間的下界、一點高於上界，條件是 0.5 × hi < lo，也就是 hi/lo < 2；區間更寬時，任何單一端都可能讓網格整個落在轉折的同一側。依 17927e6，128 MB squashfs 除了 C 的 `Skel`，hi/lo 都在 1.01 到 1.09，只取 hi；128 MB 的 C `Skel`、256 MB squashfs 與 /tmp 的 hi/lo 是 4.9 到 21，取兩端。具體值是 `prereg/design/r2_lead_grid.out` 的 B 欄（63532e8），登記時照抄，算法不因任何 Lambda 量測改變。L = 0 是 overlap（request 開始時才送），L > 0 由 init 期間的 helper 送。最大的 L 是 5.29 s（squashfs 的 `Dump`，2 × hi），低於 on-demand 的 init 上限 10 s。工作站的網格 {0, 0.04, 0.2, 2, 5} ms 不搬到 Lambda，因為 squashfs 上送 hint 要同步解壓，送出時間的尺度不同。分析以 handler 記錄的實際提前量 `lead_actual_us` 為準。
- **chunked 送出的區段大小**：兩個平台都是 32；Lambda 上 128 頁以內無上限（HC1）。依據是 `prereg/HC1-amend1.md`（32 頁等於一個 squashfs block、兩個平台同一個 plan 定義、落在 #4 已校準的 c_dispatch 範圍內）與 `results/20261212-1f9096479050-163031abaf6c/`。
- **送 hint 的系統呼叫**：工作站用 `posix_fadvise(POSIX_FADV_WILLNEED)`（r3-overlap 的 `benchmark_harness.c` 的 `plan_issue`，第 2380 行；`warmer.c` 第 177、207、234 行）。Lambda 用 `madvise(MADV_WILLNEED)`，對象是 mmap 的 mapping（`deployment/lambda/r2/deliver.c` 第 11、33、46 行；HC1 也經由第 46 行量測）。c_dispatch 兩個平台分別校準：工作站的值來自 `prereg/R4-calib.md`，Lambda 的值來自 #4 的 amend6（`prereg/R4-calib-amend6.md`，r4-costmodel 的 053827e）。論文描述送法時，要寫明兩個平台的系統呼叫。

## 指標

**主要指標**：每一對的相對變化 R = (e2e_warm(策略) − e2e_warm(baseline)) / e2e_warm(baseline)，其中 e2e_warm = `deliver_us` + `first_query_us`（`sqlite3_step` 本身）。計時邊界與 `deployment/openwhisk/PROTOCOL.md` 相同，init 不在其中。

聚合照 PROTOCOL.md §6b 與 CLAUDE.md：分析單位是 workload instance（seed）。先算每一對的 R，同一個 instance 內取 3 個 rep 的中位數，再對 10 個 instance 等權平均。

**與 PROTOCOL.md §7 的偏差（事先宣告）**：§7 要求策略與 baseline 在同一個 warm-process session 裡配對，跨 session 的比較只當 sensitivity analysis。R2 的每個點都是一個新環境，所以每一對都跨 session，這是 state 定義的一部分，不是事故。兩臂在同一個函式上、排程上相鄰，順序 AB/BA 平衡。環境之間的差異（例如落在不同主機）進入每一對的變異，由 seed 層級的 bootstrap 吸收。95% CI 用 percentile bootstrap，以 seed 為單位（n=10）重抽 10,000 次。

**次要指標（只描述，不判定）**：
- invocation 層級：每一對的 client round trip（`client_rtt_us`）差與 REPORT `Duration` 差，以及主要指標的效果占 baseline 中位 round trip 的比例。這回答「API Gateway 的 overhead 以 ms 計，200 µs 有沒有意義」。
- REPORT 的 `Init Duration` 分布，給 #3 的提前量 L 當參考。
- **hint list 建立時間（c_init，描述值，不進判定）**：R2 handler 在 init 期間用自己的計時器，把載入 plan 分成三段分開記錄，寫進每個 point 的紀錄：`bundle_read_us`（讀取 bundle.json，含 sha256）、`bundle_parse_us`（parse bundle 和 point）、`hint_build_us`（建 hint list）。只有 `hint_build_us` 是 c_init，只算 plan 真正需要的部分：每個 set 的 offsets 只算一次、邊界檢查（含確認 offset 是整數，原本由 offset_array 順帶擋下）、建 Hints，邊界檢查和 Hints 共用同一份 offsets。plan point 不建 `offset_array`，也不重算 offsets，理由和排除讀取、parse bundle 相同：真實應用不會建只給 legacy 用的 offset_array，也不會算兩次 offsets。legacy point 的 `hint_build_us` 仍含它的 `offset_array`，因為 legacy 的送法會讀它。讀取和 parse 是 harness 的副產品：測試用的 bundle 含所有 workload 和 seed 的 plan 與查詢，baseline 也要讀和 parse，所以不算 plan 的成本。切 M 軸的查詢屬於 workload，不在三段之內；`first_query` 的查找、`/proc/self/io` 的讀取、MANIFEST 雜湊、資料庫準備和開 SQLite handle 也不在三段之內。三段都是描述值，與預測並列報告，不進判定。不用 REPORT 的 `Init Duration`，因為它也包含 runtime 本身的啟動時間。定義依 #4 規格第十五版 §5（main 的 `notes/costmodel-spec.md`，commit 7516ae1）；handler 的實作在 r2-lambda 的 1f5db9a、a024ca4、8ea261b 與 39fcefa，#4 用 39fcefa 的 handler 重量 c_init。`init_us` 仍是整個 init（另含資料庫準備、開 SQLite handle、init 模式的 helper 與提前量等待），不是 c_init。工作站的 warmer 在計時區段內讀頁面清單，兩個平台計時區段的邊界畫法不同，論文要寫明（規格第十五版 §5）。
- 機制檢查：`deliver_read_bytes` 與 `query_read_bytes`。它們是 device I/O 的位元組數，不是時間。配合 fsdiag 量到的 block 大小，可以換算 delivery 與 query 各解壓了幾個 block，對照下面的預測。

## 預測（先於資料寫下，不用任何 Lambda latency）

依據三件不需要計時的事實：
1. `prereg/design/squashfs_blocks.out`：block 為 128 KB（fsdiag 實測）時，A、B 的 `Skel` 18 頁落在 13 個 block，`Skel+10` 落在 20 到 23 個，`Dump-N` 落在 22 到 27 個，`Dump` 約 4,400 頁落在 139 到 140 個；C 的 `Skel` 落在 2 個，`Skel+10` 與 `Dump-N` 落在 4 個，`Dump` 落在 15 到 16 個。
2. Linux v5.10 upstream 原始碼：squashfs 只有 `.readpage`，沒有 readahead（`fs/squashfs/file.c:498`），所以 `MADV_WILLNEED` 走 `read_pages` 逐頁呼叫 `readpage`（`mm/readahead.c:144`），`squashfs_readpage_block` 會把整個 block 填進 page cache，並用 `submit_bio_wait` 同步等 I/O 後在呼叫者 context 解壓（`fs/squashfs/block.c:119`）。Lambda 的 kernel 是 Amazon 的 5.10 分支，這一點要用 fsdiag 的 `uname` 與 Amazon 原始碼確認。
3. `prereg/design/r2_block_model.out`：走 items 表的 B-tree 求出每個 first query 的路徑（三層：root、第二層 interior、leaf），再扣掉 init 開 handle 時已讀進來的 page 1 所在 block，算出 request path 上要解壓的冷 block 數。

推論（128 KB block，即 fsdiag 量到的大小，模型的 min 到 max）：A、B 的 baseline 在 request path 上解壓 1 到 2 個冷 block。`Skel` 在 delivery 裡解壓 12 個，first query 再解壓 0 到 1 個，合計 12 到 13 個；`Skel+10` 合計 20 到 23 個；`Dump-N` 22 到 26 個；`Dump` 138 到 139 個。C 的 baseline 是 2 個，`Skel` 2 個，`Skel+10` 與 `Dump-N` 3 到 4 個，`Dump` 14 到 15 個。

> **只適用於 M = 1。** 下面的方向預測與判定表只登記 M = 1 的格子。M = 10 與 M = 100 的預測，在 `r2_block_model` 併入 #4 的 `model/costmodel.py`（介面見 `prereg/drafts/R3.md`〈與 #4 的介面〉）之後，由 `cold_reads("squashfs_128k", …)` 產生，在 Lambda batch 之前另行 commit。在那之前，M > 1 的格子沒有登記的預測。

**預測就是 `prereg/design/r2_block_model.py` 的輸出，不另作文字判斷。** 腳本假設 request path 上每個冷 block 成本相同、其他成本可略，對每個 seed 算 R_pred = 策略的冷 block 數 / baseline 的冷 block 數 − 1，再用下面判定表的同一個 margin 0.10 分類：10 個 seed 全部 > +0.10 為「增加」，全部 < −0.10 為「降低」，全部落在 ±0.10 內為「margin 內」，其他為「未定」。只登記類別，R_pred 是 block 比值，不是 latency。登記的是 `prereg/design/r2_block_model.out` 中標為 `registered`（128 KB，fsdiag 實測）的 12 列，128 MB 與 256 MB 用同一個預測：

| workload | `Skel` | `Skel+10` | `Dump-N` | `Dump` |
|---|---|---|---|---|
| A | 增加 | 增加 | 增加 | 增加 |
| B | 增加 | 增加 | 增加 | 增加 |
| C | margin 內 | 增加 | 增加 | 增加 |

「增加」對應判定表的「增加」（CI 下界 > +0.10），「margin 內」對應「等價」（CI 完全落在 ±0.10 內）。C 的 `Skel` 落在 margin 內，是因為它在 delivery 裡解壓的 block，正是 baseline 的查詢本來也要解壓的那兩個。標為 `reference` 的 1 MB 列只作對照，不登記。

**R_pred 沒有算進 hint 系統呼叫本身的成本。** 模型只數冷 block，不算每頁一次 `MADV_WILLNEED` 的呼叫與 page cache 查找。`Dump` 有約 4,400 頁，這部分成本隨頁數增加，所以 `Dump` 實際增加的幅度可能比 R_pred 大，但方向不變。這也是只登記方向、不登記 R_pred 數值的另一個理由。

**機制假設 H-sync（依 upstream 原始碼，不是量測）**：在 squashfs 上，`MADV_WILLNEED` 在呼叫者的 context 裡同步解壓 plan 的每個冷 block，所以解壓成本落在 `deliver_us` 裡。檢驗方式是 hint 呼叫本身的計時，在 Lambda batch 裡、只用 package storage 的點。設 c_q 為 baseline 點的 `first_query_us / query_read_bytes`，c_d 為策略點的 `deliver_us / deliver_read_bytes`（只取 `deliver_read_bytes` > 0 的點），各取同一記憶體大小內的中位數。
- c_d / c_q ≥ 0.5：同步，H-sync 成立。
- c_d / c_q ≤ 0.1：解壓不在呼叫裡，H-sync 不成立。
- 其他：未定。
若 fsdiag 顯示 `read_bytes` 不可用，改用 `r2_block_model.out` 的 block 數取代兩個分母。H-sync 不成立時，主要預測的理由要重新檢討，但判定照登記的規則做，不因此改規則。

這個預測若成立，代表論文的主結論不能直接搬到 squashfs 上的 Lambda。

## fsdiag 決定的事（已填入，來源 `results/20261207-ccf5b168b104-56693e0f7336/fsdiag_m128.json`、`fsdiag_m256.json`）

fsdiag 在 2026-12-07 以 commit `ccf5b16` 的 package 執行，兩個函式部署的 CodeSha256 都等於打包值（`results/20261207-ccf5b168b104-56693e0f7336/codesha_r2.txt`）。它不記錄任何時間。

- **block 大小是 128 KB。** `statvfs('/var/task').f_bsize` = 131072。span 探測：冷讀一個區段開頭之後，+4、+60、+124 KB 都由記憶體供應，+132 KB 以上全部 miss，兩種記憶體大小都一樣。上面的預測因此改用 `r2_block_model.out` 的 128 KB 列。
- **`read_bytes` 可用。** `/var/task` 與 /tmp 的 `controls.usable` 都為真。在 squashfs 上一次冷讀扣 82 到 98 KB，等於一個 128 KB block 壓縮後的大小；在 ext4 上扣 4 KB。
- **kernel 是 `5.10.255-273-275.1133.amzn2.x86_64.microvm`。** Amazon 的 `amazon-5.10.y/master`（5.10.274）的 squashfs 仍只有 `.readpage`（`fs/squashfs/file.c:498`），readpage 段落與 upstream v5.10 逐行相同，`squashfs_readpage_block` 仍以 `grab_cache_page_nowait` 填滿整個 block（`fs/squashfs/file_direct.c:61`），`block.c:119` 仍是 `submit_bio_wait`。`fs/squashfs/` 自 5.10 以來的 commit 沒有 readahead 的 backport。H-sync 的原始碼依據因此在 Lambda 的 kernel 上同樣成立。
- **WILLNEED 填到提示頁以外，不跨 block。** 只對區段第 0 頁下 hint，+4 KB 那頁隨即在記憶體裡，+132 KB 與 +1020 KB 是 miss。willneed 探測沒有測 +124 KB，所以「填滿整個 block」是由 span 探測（同一條 readpage 路徑）推得，不是 willneed 探測直接量到。
- **DONTNEED 在 squashfs 上有效。** 讀完一個 1 MB 區段再 DONTNEED，探測是 miss，control 組是 hit。
- **mincore 仍是 EPERM。** C delivery library 在 Lambda 上載入，4 頁 hint 全被接受。

## 與 #4 的分工

R2a 只判定方向：每一格是增加、降低，還是落在 margin 內，依據是上面引用的 block model 與下面的判定表。#4 的 cost model 另外預測 ΔT 的大小，以及各策略落在哪個 region。#4 的 Lambda 預測 commit 進 `predictions/` 之後，R2a 在結果回報中引用它，與實測並列，但 R2a 的判定規則與上面登記的方向不因此改變。

## 樣本、執行與有效性

- 排程：`driver.py schedule --seed <登記值> --reps <R>`。每個 (函式, workload, 策略, pragma, rep) 裡，10 個 seed 剛好一半先跑 baseline，一半先跑策略。pair 以 seeded shuffle 排序，兩臂相鄰。整份排程在第一個 invocation 之前存檔。
- **rep 數 R = 3（已定，2026-12-19）**。分析單位是 workload instance（seed），每個 instance 內取 3 個 rep 的中位數，rep 不是獨立樣本。理由是每個點都在不同的環境，甚至不同的主機上，3 次的中位數比單次穩定。R2a 與 R2b 合計 20,160 個 invocation（見〈Lambda 計時 batch 的費用估算〉）。
- 有效性（不過就作廢該點與它的整對，並回報作廢率）：driver 每一列的 `valid`。它要求 handler 的 `measured_valid`（`point_id` 與 bundle sha256 相符、`fresh_environment`、oracle 通過、delivery 數等於計畫頁數），REPORT 有 `Init Duration`（cold start 的平台端證據），而且 invoke 沒有重試（driver 的 client 設為不重試，`retry_attempts` 必須是 0）。
- 身分：`make_bundle.py` 拒絕 sha256 不是 `2504a6b1…` 的 DB，也拒絕和 HEAD 不同的輸入檔。driver 開跑前比對每個函式部署的 `CodeSha256` 與 `r2.zip`，並把它寫進每一列。
- 序列化：所有量測都在 AWS 上。本機只跑 driver，driver 一次只跑一個點，所以 `scripts/bench_lock.sh` 不適用。driver 執行期間本機不跑其他 benchmark。
- 有效樣本數是 10（workload instance），不是 pair 數，也不是 rep 數。

## Lambda 計時 batch 的費用估算（2026-12-19，推估，不是量測）

R2a 與 R2b 在同一個 Lambda 計時 batch 裡交錯執行，費用一起估。每個點的實際秒數是 Lambda latency，在 `predictions/` commit 之前不能量也不能讀，所以下面把費用寫成「每點平均計費秒數」的函數，另外給一個由函式設定決定的上限。這個估算沒有用任何 Lambda latency，也沒有用已發表的 probe 值。

**格數的假設。** driver 目前只排 legacy 的策略，plan point 還沒加進排程，所以 arm 清單依設計列出。
- 每個策略各配一個相鄰的 baseline（`driver.py` 的 `schedule`），共 14 對、28 個點：
  - 串行 perpage 的 `Skel`、`Skel+10`、`Dump-N`、`Dump`；
  - `Dump` chunked；
  - `Dump` hybrid；
  - `Dump` lead-L 與 `Skel` lead-L，各取 4 個 L（L = 0 的 overlap 加 0.5、1、2 × t_deliver）。
- 每個點只 invoke 一次，m = 100，M ∈ {1, 10, 100} 都取自同一個 invocation 的 `t_end_us`。若 M 改成分開的點，費用乘以 3。
- 層：storage 2（package、/tmp）× 記憶體 2（128、256 MB）× workload 3 × seed 10 × pragma 2 = 240 層。
- 點數：R = 1 是 240 × 28 = 6,720；R = 3 是 20,160。每點一個新 environment，所以每點一次 request、一次 INIT。

**計費規則。**
- 2025-08-01 起，ZIP 套件加 managed runtime 的 on-demand 函式，INIT 階段也計入 billed duration（AWS Compute Blog）。所以每點的計費秒數是 init 加 invocation。
- 單價：x86 每 GB-秒 $0.0000166667，每百萬 request $0.20。這是 US East (Ohio) 的單價，ap-southeast-2 的單價開跑前要在 AWS 的定價頁確認。
- 永久免費額度：每月 1M request、400,000 GB-秒，和帳號的 free plan 或 paid plan 無關。
- 兩種記憶體各占一半，平均 0.1875 GB。

**費用（USD，未扣免費額度；括號內是扣掉 400,000 GB-秒之後）。**

| 每點平均計費秒數 | R = 1（6,720 點） | R = 3（20,160 點） |
|---|---|---|
| 2 s | 0.04（0） | 0.13（0） |
| 5 s | 0.11（0） | 0.32（0） |
| 10 s | 0.21（0） | 0.63（0） |
| 30 s | 0.63（0） | 1.89（0） |
| 310 s（上限） | 6.51（0） | 19.53（12.86） |

- 上限的 310 s 是 on-demand 的 init 上限 10 s，加上函式 timeout 300 s（`lambda.conf` 的 `TIMEOUT_S`）。每個點都跑滿才會到這個值。
- 每點平均不超過 317 s（R = 1）或 106 s（R = 3）時，duration 全部落在免費額度內。
- request 費用：R = 3 時 20,160 次，約 $0.004，也在免費額度內。
- 其他費用都很小：
  - CloudWatch Logs 的 REPORT 行，每點約 1 到 2 KB，R = 3 時約 20 到 40 MB；
  - S3 上的 zip；
  - `UpdateFunctionConfiguration`，不收費。
- 前提：同一個月沒有其他 Lambda 用量。fsdiag 與 HC1 的費用都在免費額度內。
- R = 3 已定，所以適用的是 R = 3 那一欄。
- 上表是規則 B 之前的格數。規則 B 讓 lead-L 的 arm 多出 57 個 L 值（`prereg/design/r2_lead_grid.out`），每個 L 值多一對點，R = 3 時共約 27,000 點（+34%）。照同樣的單價，每點平均 10 s 約 $0.84、30 s 約 $2.53、上限 310 s 約 $26.16（扣掉免費額度後約 $19.49）；每點平均不超過 79 s 時 duration 全部落在免費額度內。
- 開跑前要在 AWS 的定價頁確認 ap-southeast-2 的單價，並確認帳號的免費額度。2025-07-15 之後開的帳號，free plan 與 paid plan 的規則可能不同。

## 判定規則

每個 (workload, 策略, 記憶體, pragma) 分開判定，margin 用論文 portability 圖已經使用的 neutral band，|R| < 0.10。

| 結果 | 條件 |
|---|---|
| **降低** | CI 上界 < −0.10 |
| **增加** | CI 下界 > +0.10 |
| **等價** | CI 完全落在 (−0.10, +0.10) |
| **未定** | 其他情況。照實回報，不追加 run，由 PI 決定 |

## 兩種結果各自對論文的影響

- **多數格符合上表的預測**：論文在 Lambda 上的建議要改寫。selection 的單位在 squashfs 上是 block，不是 page。資料留在 package 時，request path 上的 prefetch 有害，guidance 要指向 R2b（/tmp）或 init 期間的 prefetch（#3）。依護欄第 5 條，改寫範圍由 PI 決定。
- **A、B 上 `Skel` 或 `Skel+10`「降低」**：與預測相反，代表 block 0 以外的解壓成本被 first query 的 dependent miss 蓋過，或 Lambda 的 kernel 與 upstream 不同。先用機制檢查找原因，再寫進論文。
- **等價或未定**：照實寫出 CI，由 PI 決定。

## 完成條件（依護欄第 2 條：不寫結果方向）

- 登記的所有點都跑完，或作廢並記錄原因。
- 原始資料存在 `results/<date>-<git-sha>-<config-hash>/`。
- 依上表判定每一格，連同作廢率與機制檢查一起回報。

## 範圍外

- 一個環境裡的第二個以後的 request（warm environment 的部分冷資料）。
- Provisioned concurrency 與 SnapStart（PI 決定：on-demand）。
- arm64。
