> **DRAFT. 不算登記。** 這份草稿放在 `prereg/drafts/`，可以修改。核准後另存為 `prereg/R4-calib.md` 並 commit，之後不再修改，然後才執行。

# R4-calib：#4 cost model 的工作站校準（L_miss、L_hdr,4、L_hdr,1、c_dispatch、c_fixed）、header readahead 探測與 header 規則的驗證

> 起草：2026-12-10（#3 session，commit d24e840）。修訂：2026-12-10（#4 session）。branch `r4-costmodel`（自 `main` c7a55dc 分出）。DB `pipeline/preparation/layout_rewriter/runs/test.db`（sha256 `2504a6b1…`，26,331 頁，XFS on `/dev/nvme1n1`）。
> 依據：#4 規格 `notes/costmodel-spec.md`（main f33edac，2026-12-11 進 repo，merge 進 r4-costmodel 為 5c3a701）§2、§3、§4、§8。逐條對照見〈規格對齊〉。
> 校準只用 microbenchmark，不用任何 batch 的結果擬合參數。unified_v7 只在校準之後當 in-sample 對照，並標明。

本草稿分三部分。**A** 是校準（計時）。**B** 是 header readahead 的系統性探測（不計時，規格 §3：寫進 `cold_reads()` 之前要先做；已執行）。**C** 是 B 之後寫出的 header 規則的 held-out 驗證（不計時）。三者分開核准、分開執行，都經 `scripts/bench_lock.sh`。

---

# A. 校準

> 2026-12-11 interrogate 之後的修正見 `prereg/R4-calib-amend1.md`（copy-on-write fault、`WARM_*` 環境、格數 100、單一 round 的 CI、範圍外的頁、讀不到頻率、不完整的資料）。c_warm 改為「第一次碰已在 cache 的頁」見 `prereg/R4-calib-amend2.md` 與 `prereg/R4-calib-amend4.md`（新增 `warm_page`、`warm_hdr`，每格 150 個樣本，共 15,500 個樣本、120 格，config hash `235199cd`，推估 83 到 134 分鐘）。

## 目的

量出 #4 cost model 的校準參數（規格 §2、§4：L_miss，含兩種 header 冷讀；c_dispatch；c_fixed），供 `model/costmodel.py` 使用。這是校準，不是假設檢驗：沒有方向預測，也沒有 margin。事先固定的是量法、樣本數、有效性規則與統計量；結果不論落在哪裡都照登記的方式回報，不追加樣本。

## 量什麼

| 量 | 定義 | 格 |
|---|---|---|
| **L_miss** | 一次冷讀事件的延遲。`mmap`：從新建的 mapping 讀一個冷頁的一個 byte（一次 major fault，觸發 32 頁 read-around）。`pread`：對冷頁做一次 4 KB `pread`。只計這一個操作。 | storage × CPU 配置 |
| **L_hdr,4** | header 冷讀的第一種（規格 §3）：SQLite 每個 query 的第一次讀，對第 1 頁 offset 24 做 16 byte `pread`（檢查 file change counter），檔案全冷，這次讀進第 1 到 4 頁。`mmap` storage 時檔案同時有 mapping，`pread` storage 時沒有；兩者都是同一個 `pread`。calib 的量名 `lmiss_hdr4`。 | storage × CPU 配置 |
| **L_hdr,1** | header 冷讀的第二種（規格 §3）：同一個 `pread`，但第 2 頁已經駐留，如同 plan hint 了第 2 頁；這次只讀進第 1 頁。計時前（reset 之後、空轉之前）從另一個 open file 對第 2 頁送 `POSIX_FADV_WILLNEED`（和 warmer 相同），等到它駐留。calib 的量名 `lmiss_hdr1`。第三種（第 1 頁已 hint，header 讀命中）沒有冷讀，不量。 | storage × CPU 配置 |
| **c_dispatch** | 送 `POSIX_FADV_WILLNEED` hint 本身的成本，不含讀 page list。冷檔案上依位址遞增送 n 次，每次 k 頁，n·k = 4,096 頁；計整個迴圈，除以 n。另記錄第 j = 1、2、4、…、n 次時的累計時間。 | k ∈ {1, 8, 32} × storage × CPU 配置 |
| **c_fixed** | 送出成本中不隨 N 變化的部分，包括讀 page list。沿用 harness 的同一條程式路徑：執行 `pipeline/engine/prefetch_warmer/src/warmer`，環境變數和 `run_experiment.write_deliver_script` 給的相同（`WARM_METHOD=fadvise`；chunked 另加 `WARM_DELIVERY=coalesce WARM_CHUNK_PAGES=32`）。page list 在 reset 之前寫好，所以 warmer 讀到的是冷檔案，和 harness 相同。記錄 warmer 自己回報的 `parse_us` 與 `deliver_us`（perpage 模式兩者不可分，全在 `deliver_us`）。 | warmer 模式 {perpage, coalesce} × N ∈ {1, 4, 16, 64} × CPU 配置 |

- **為什麼分兩種 header 冷讀**：規格 §3、§4 要求量第一個 query 實際付的每一種冷讀事件。B 的探測（`results/2026-12-10-ea3fc66-hdrprobe-02c65ceb/`）顯示 header `pread` 有三種情況：第 1 到 4 頁都冷時讀進 1 到 4 頁（H1，baseline 與 `layers_*` 以外不 hint 第 2 頁的格子）；第 2 頁已 hint、第 1 頁沒 hint 時只讀第 1 頁（1,680 格，大部分策略）；第 1 頁已 hint 時命中。原本的 pread `lmiss` 避開第 1 到 12 頁而且只讀進 1 頁，量不到前兩種。
- **c_warm 與緊接著重讀**（使用者 2026-12-11，修訂 2）：c_warm 是「第一次碰已在 cache 的頁」，由 `warm_page`（一般頁）與 `warm_hdr`（header 讀）量：每個樣本重新開檔、重新 map，reset 後從另一個 open file 以 `POSIX_FADV_WILLNEED` 把那一頁讀進來，空轉、等待後單獨計時第一次讀取。每避免一次冷讀所省下的時間是 L_miss − c_warm（`lmiss` 對 `warm_page`，`lmiss_hdr4`、`lmiss_hdr1` 對 `warm_hdr`）。另外，每一種 L_miss 事件在計時的冷讀之後，同一個 process 緊接著用同樣的方式再讀同一頁一次，記在 `t_warm_ns`；這個「緊接著重讀」只是描述欄位，不進模型。
- **c_dispatch 與 c_fixed 的分界**：讀 page list 歸 c_fixed，不算進 c_dispatch（使用者 2026-12-10）。calib 的 dispatch 迴圈本來就不讀 page list。
- k = 1 是 per-page 送法，k = 32 是 chunked 的上限 W，k = 8 是中間點。每個 (storage, CPU 配置) 對三個中位數做最小平方，per-call = a + b·k。
- 4,096 頁接近 `Dump` 的大小（約 4,400 頁），讓佇列深度和實際送 `Dump` 時同一個數量級。
- c_dispatch 也分 storage：工作站兩種設定都用同一個 `posix_fadvise` 送 hint，差別只在送的時候檔案有沒有被 map。預期兩者相同，等於一組重複量測。
- 頁的位置：以 seed 決定的均勻隨機頁，避開第 1 到 12 頁；`lmiss` 的 32 頁 window 必須完整落在檔內；`dispatch` 與 `cfixed` 的區段以 k 頁對齊、互不重疊、位址遞增（`cfixed` 的頁可能相鄰，coalesce 模式會合併成較少的 range，記錄在 `w_ranges`）。**不用** unified_v7 的凍結頁集合。

## CPU 配置

query 用的核心和 R3 一樣，都是 CPU 10。整個程序經 `scripts/bench_lock.sh`（`taskset -c 8-15`），`calib` 自己 `sched_setaffinity` 到 10，失敗就停止。

| 配置 | 限制 | 空轉之後的等待 | 用途 |
|---|---|---|---|
| **u** | 無 | 0 | 不限 CPU。與現行 harness 相同：空轉後立刻執行。 |
| **u_w100** | 無 | 100 ms | 對照組：和 b 一樣等 100 ms，但沒有配額。 |
| **u_w200** | 無 | 200 ms | 對照組：閒置時間和 b100 相當（b100 的空轉被節流約 90 ms，再等 100 ms）。 |
| **b100** | `systemd-run --user --scope -p CPUQuota=7% -p CPUQuotaPeriodSec=100ms`，`cpu.max` 必須是 `7000 100000` | 100 ms | 最接近 Lambda 128 MB |
| **b14** | 同上，以 `CPUQuotaPeriodSec=10ms` 請求，`cpu.max` 必須是 `1000 14285`（14.3 ms） | 100 ms | 週期的敏感度 |

**為什麼要兩個 u_w**：在 b 配置下，10 ms 的空轉用完配額後會被節流，所以計時開始前核心已經閒置了一段時間。這台機器的 cpufreq 是 `amd-pstate-epp`，governor `powersave`，EPP `balance_performance`，閒置時頻率會降。u_w100 只對齊「等 100 ms」，u_w200 對齊 b100 的實際閒置時間。每個樣本都記錄實際閒置時間與頻率，所以兩種對照都可以直接比對。程式檢查時（scratch 檔，每格 2 個樣本，不是量測）讀到的閒置時間中位數是 u 0.1 ms、u_w200 200.4 ms、b100 192.5 ms。

**每個樣本記錄**：
- `scaling_cur_freq`（CPU 10）三次：空轉後、計時前、計時後。來源是 sysfs，不需要 root；在這個 kernel（6.17）上它是最近一個 tick 內 APERF/MPERF 的平均，所以只是粗略的值。`perf_event_paranoid` 是 4，不能用 cycle counter。
- 空轉的牆鐘時間、等待的牆鐘時間，以及閒置時間 = 從空轉開始到計時開始的牆鐘時間，減去這段時間內本執行緒的 CPU 時間（`CLOCK_THREAD_CPUTIME_ID`）。被節流的時間算作閒置。
- scope 的 `cpu.stat` 在「空轉加等待」與「計時」兩段的 `nr_periods`、`nr_throttled`、`throttled_usec` 差值。

## 每個樣本的程序（照 `benchmark_harness` 的順序）

1. `cfixed`：先把 n 頁的 page list 以 warmer 的格式（`page_number,file_offset`）寫進 `model/microbench/build/lists/`。
2. 開檔；`mmap` storage 同時建立整個檔案的 mapping（如同 SQLite 的 mmap）。handle 在 reset 之前就開好，與 harness 相同。每個樣本都重新開檔，所以檔案的 readahead 狀態也是新的。
3. reset：對 mapping 做 `MADV_COLD`、`MADV_PAGEOUT`、`MADV_DONTNEED`，然後執行 `/usr/local/sbin/drop-caches`（sync 加上整台機器的 drop_caches，和 harness 相同）。DB 在 XFS 上。DB 的 inode 因為 fd 開著而不會被回收；XFS 把資料的 extent list 放在記憶體中的 inode 裡，所以 reset 之後的第一次冷讀應該不必重讀 extent metadata（推論，沒有量過）。
4. 檢查：整個檔案的駐留頁數必須是 0（mincore）；`cfixed` 另外檢查 page list 檔沒有任何駐留頁。`lmiss_hdr1` 接著從另一個 open file 對第 2 頁送 `POSIX_FADV_WILLNEED`、關檔，每 1 ms 檢查一次直到第 2 頁駐留（最多 2 s），記錄第 1 到 33 頁的駐留區段（`primed`）。
5. 空轉 10 ms（wall clock，和 harness 的 `spin_warm_cpu` 相同），讀頻率；依配置等 0、100 或 200 ms，讀頻率。
6. 計時區段：`CLOCK_MONOTONIC`，前後讀 `getrusage` 與 scope 的 `cpu.stat`；計時後讀頻率。`lmiss` 與兩種 header 冷讀在計時區段之後緊接著做熱讀對照（同一頁再讀一次，單獨計時）。`cfixed` 的計時區段是 fork 並執行 warmer、等它結束；記錄的值是 warmer 自己計的 `parse_us + deliver_us`。
7. 機制檢查（計時之後）：`lmiss` 記錄 32 頁 window 的駐留頁數，以及第 p-17 到 p+16 頁的駐留區段；兩種 header 冷讀記錄第 1 到 32 頁的駐留頁數，以及第 1 到 33 頁的駐留區段（`post_pages`，有效性規則用它逐頁檢查這次事件讀進了哪些頁）；`dispatch` 與 `cfixed` 每 1 ms 用 mincore 檢查一次，直到所有 hint 的頁都駐留或超過 2 s；全部記錄整個檔案的駐留頁數。
8. `pread` storage 在第 5、6 步不保留 mapping，檢查時才臨時 map。

## 樣本與輪替

- 10 個 round。每個 round 內，5 種配置依 seed 決定的順序各跑一個 `calib` process（共 50 個）。每個 process 跑 250 個樣本、順序打亂：`lmiss`、`lmiss_hdr4`、`lmiss_hdr1` 每種 storage 各 30 個；`dispatch` 每個 (storage, k) 5 個；`cfixed` 每個 (模式, N) 5 個。
- 每格的樣本數（修訂 1、2）：`lmiss`、`lmiss_hdr4`、`lmiss_hdr1` 300，`warm_page`、`warm_hdr` 150，`dispatch`、`cfixed` 50。共 120 格、15,500 個樣本，每個 process 310 個樣本。config hash `235199cd`（修訂 2 之前：100 格、12,500 個樣本、`47a0e41f`；修訂 1 之前寫成 70 格是 `plan` 的錯算；加入 `lmiss_hdr1` 之前 60 格、9,500 個樣本、`cfcbbc17`）。修訂 2 重新產生整個排程，既有各量的 seed（因此 `lmiss` 取的頁）、樣本順序與第 2 到 10 個 round 的配置順序都和修訂 1 的排程不同；當時沒有任何資料。
- 時間（推估，沒有量過）：unified_v7 跑 52,570 列用了 6.2 小時，每列 0.42 秒，每列都做同樣的 drop-caches reset，外加開 SQLite 與查詢。calib 一個樣本做的事比較少，假設 0.2 到 0.4 秒，再加上平均每個樣本約 0.12 秒的等待與節流，12,500 個樣本合計 67 到 108 分鐘，熱讀每個樣本只多幾微秒，不改變推估（`run_calib.py plan` 沿用每樣本 0.25 到 0.6 秒的假設，印出 52 到 125 分鐘）。程式檢查時用的是只清單一檔案的假 helper，每個樣本 0.21 秒，不能代表真正的 drop_caches。
- 這台機器有其他使用者的工作。開始與結束時記錄 load；drop_caches 會清掉整台機器的 cache，和 harness 每個 run 的做法相同。

## 有效性（不過就丟掉該樣本，依原因回報件數）

- `rc`：計時的 syscall 或讀取沒有錯誤；`cfixed` 是 warmer 正常結束且輸出可解析。
- `cold`：計時前整個檔案沒有任何駐留頁。
- `cpu_max`：b100、b14 的 scope `cpu.max` 等於登記值。
- `fault`：mmap 的 `lmiss` 剛好一次 major fault。
- `pages`（規格 §4，逐頁檢查這次事件讀進了哪些頁）：mmap 的 `lmiss` 之後，第 p-17 到 p+16 頁中剛好是 read-around window 第 p-16 到 p+15 頁駐留；pread 的 `lmiss` 之後剛好只有第 p 頁；`lmiss_hdr4` 之後，第 1 到 33 頁中剛好是第 1 到 4 頁；`lmiss_hdr1` 之後剛好是第 1、2 頁。
- `pages` 另外要求整個檔案的駐留頁數等於這種事件應讀進的頁數（mmap `lmiss` 32、pread `lmiss` 1、`lmiss_hdr4` 4、`lmiss_hdr1` 2）（修訂 1）。
- `minflt`：`lmiss` 與兩種 header 冷讀的計時區段沒有 minor fault（修訂 1；calib 在空轉前先寫一次讀取 buffer，解除 helper 的 fork 留下的 copy-on-write）。
- `freq`：三個時點的頻率都讀得到（修訂 1）。
- `primed`：`lmiss_hdr1` 在空轉之前，第 1 到 33 頁中剛好只有第 2 頁駐留。
- `delivered`：`dispatch` 與 `cfixed` 的所有頁在 2 s 內都駐留。
- `list_cold`：`cfixed` 在 warmer 執行前，page list 檔沒有任何駐留頁。
- `warmed`：`cfixed` 的 warmer 回報 `warmed_pages` 等於 n。

## 統計量（`model/microbench/summarize.py`，事先固定）

- **L_miss**、**L_hdr,4**、**L_hdr,1** = 每格有效樣本的中位數（µs）。**c_dispatch** = 每格 t / n 的中位數（µs 每次呼叫），每頁成本再除以 k；另外列出 a + b·k fit。
- **c_fixed** = 每個 (warmer 模式, CPU 配置)，以四個 N 的中位數 `parse_us + deliver_us` 做最小平方 send(N) = c_fixed + slope·N 的截距。slope 只是描述，c_dispatch 以 calib 的 dispatch 為準。另列各 N 的 `parse_us` 中位數。
- **c_warm 與省下的時間**（修訂 2）：每個 (storage, CPU 配置) 的 `warm_page`、`warm_hdr` 中位數與 CI（主表）。省下的時間 = L_miss 中位數減對應 c_warm 中位數，兩個中位數都只用兩格都有有效樣本的 round（表上寫明用了幾個 round），CI 用同一組重抽的 round 同時算兩個中位數再相減；c_warm 的 CI 沿用主表的值。每個 (冷讀種類, storage, 配置) 一列，任一格沒有有效樣本時寫明。緊接著重讀（`t_warm_ns`）的中位數與逐樣本 `t_ns − t_warm_ns` 只描述。
- **頻率與節流**：每個 CPU 配置，所有有效樣本在空轉後、計時前、計時後三個時點的 `scaling_cur_freq` 分布（每 500 MHz 一格的件數，與 p10、p50、p90）；「空轉加等待」與「計時」兩段的節流計數（`nr_throttled > 0` 的樣本比例、`nr_throttled` 與 `throttled_usec` 的總和、`throttled_usec` 的中位數）。
- 95% CI：以 round 為單位的 cluster bootstrap（重抽 round、合併樣本、取中位數），10,000 次。
- 精確度目標：半寬 ≤ 中位數的 5%。沒達到的格子照實回報，不追加樣本。有效樣本來自少於 2 個 round 的格子沒有 cluster 區間，CI 記為 n/a，判為不達標（修訂 1）。
- 描述用、不判定：throttled 的樣本比例、`lmiss` 後的 window 駐留頁數、兩種 header 冷讀後第 1 到 32 頁的駐留頁數、每個 checkpoint j 的單次成本、三個時點的頻率中位數、閒置時間中位數。
- **in-sample 對照（標明，校準之後才做）**：unified_v7 的 per-page dispatch 對頁數的線性關係（64 µs + 1.5 µs/頁，#4 session 由 v7 的批次平均算出）。只比斜率與 c_dispatch(k = 1)；v7 的截距包含讀 page list，要和 c_fixed（perpage）比，不和 c_dispatch 的 a 比。

## 輸出

`results/<date>-<git-sha>-<config-hash>/`（只新增，不覆寫）：`env.txt`（git sha、config hash、設計常數、calib 與 warmer 原始碼和執行檔的 sha256、DB sha256、kernel、governor、EPP、頻率來源、NVMe 型號、`nr_requests`、`read_ahead_kb`、systemd 版本、開始與結束的 load）、`plans/`（每個 process 的樣本清單）、`raw.csv`（每個樣本一列）。`summarize.py` 的輸出存成同一目錄下的 `calibration.tsv`。

## 執行

```
python3 model/microbench/run_calib.py build
python3 -I model/microbench/run_calib.py plan          # 只印排程，不量
scripts/bench_lock.sh python3 -I model/microbench/run_calib.py run
python3 -I model/microbench/summarize.py results/<dir> > results/<dir>/calibration.tsv
```

### 執行紀錄

- 2026-12-11 第一次執行（commit 65ba3b8，`results/2026-12-11-65ba3b8-235199cd/`，經 bench_lock）：執行它的 Claude Code 背景 shell 隨 session 結束而被終止，停在第 17/50 個 process，5,080/15,500 個樣本，calib 沒有報錯。資料不完整，保留不用（`STOPPED.txt`）。
- 2026-12-11 第二次執行（commit 46e7a4a，merge main 之後加上 main 的環境指紋，`results/2026-12-11-46e7a4a-235199cd/`，經 bench_lock，`setsid` 執行，21:56Z 到 00:34Z 約 158 分鐘，推估是 67 到 108 分鐘）：`raw.csv` 15,500/15,500 個樣本，`calibration.tsv` 由 `summarize.py` 產生。`fingerprint.txt` 102 行（開始、每個 process 前後、結束），每行的 host、kernel、microcode、disk 都相同；`harness=missing`，因為這個 worktree 沒有 build `benchmark_harness`，A 也不用它（calib 與 warmer 的 sha256 在 `env.txt`）。
  - **`lmiss_hdr1` 在有閒置的四個配置幾乎全部無效**（依登記的 `pages` 規則）：u 是 296/300 與 299/300 有效（`post_pages` 1-2）；u_w100、u_w200、b100、b14 每格 0 到 8 個有效，其餘的讀取之後第 1 到 4 頁都駐留（`post_file` 4），中位數約 106 µs（u 的有效樣本約 61 µs）。`primed` 全部是 2-2，所以計時前只有第 2 頁駐留。這和 B 的 H3 描述（只有第 2 頁駐留的格子，第 3、4 頁之後才駐留）有關，但機制依使用者 2026-12-11 的決定不追。之前的程式檢查只在配置 u 上跑 `lmiss_hdr1`，所以沒有看到。這幾格沒有足夠的樣本，依登記不追加。**這個 process 沒有持有 bench lock**（繼承下來的 fd 9 必須是鎖檔，而且對它 `flock(LOCK_EX|LOCK_NB)` 成功；`bench_lock.sh --status` 只回答「有沒有人持有」，別人的 benchmark 在跑時也會通過，所以不用它）；working tree 有未 commit 的改動；calib 執行檔比原始碼舊；warmer 不存在；drop-caches helper 不存在或不是 setuid；DB 的 sha256 不符；結果目錄已經存在。

## 已做的程式檢查（不是量測）

2026-12-10，#4 session，全部經 bench_lock：
- `calib` 以 `-Wall -Wextra` 編譯，沒有警告。
- 鎖檢查（私有的 `BENCH_LOCK_FILE`，並暫時 touch `calib.c` 讓流程停在下一條檢查，之後還原 mtime）：直接執行、只設遮罩、別人持有鎖時只設遮罩、別人持有鎖時自己對鎖檔開 fd 9，四種都被拒絕；經 bench_lock 時通過鎖檢查，停在未 commit 的檢查。沒有建立結果目錄。
- XFS 上的 20 MB 隨機 scratch 檔，假 helper 只對 scratch 檔與 page list 做 `fsync` 與 `POSIX_FADV_DONTNEED`，不清整台機器的 cache，不碰 DB；u、u_w200、b100（真的 CPUQuota scope）各跑一個 process，每種量、storage、k、N、warmer 模式各 2 個樣本，共 108 個。結果：計時前駐留頁數全部是 0；rc 全部是 0；mmap `lmiss` 一次 major fault、window 32 頁；pread `lmiss` window 1 頁；`lmiss_hdr` 之後第 1 到 32 頁有 4 頁駐留；`dispatch` 與 `cfixed` 全部送達；page list 全部是冷的；warmer 的 `warmed_pages` 都等於 n；b100 的 `cpu.max` 是 `7000 100000`，計時區段內沒有被節流；頻率與閒置時間的欄位都有值。資料沒有保留。
- `summarize.py` 在這份輸出上跑過，c_fixed 的 fit 有輸出。

2026-12-11，加入兩種 header 冷讀與逐頁的有效性規則之後，經 bench_lock：
- `calib` 以 `-Wall -Wextra` 編譯，沒有警告。
- XFS 上的 20 MB 隨機 scratch 檔，同樣的假 helper，配置 u，`lmiss`、`lmiss_hdr4`、`lmiss_hdr1` 每種 storage 各 3 個樣本，加 `dispatch` 與 `cfixed` 各 1 個，共 20 個。每列 41 欄，和 `COLUMNS` 相同。20 個全部有效：mmap `lmiss` 的 `post_pages` 剛好是 p-16 到 p+15（前後各多看的一頁都不駐留）；pread `lmiss` 剛好是 p；`lmiss_hdr4` 是 1-4；`lmiss_hdr1` 的 `primed` 是 2-2，`post_pages` 是 1-2。
- 把上述樣本的 `post_pages` 或 `primed` 改成錯的值（mmap window 多一頁、pread 多一頁、`lmiss_hdr4` 讀到 1-12、`lmiss_hdr1` 讀到 1-4、`primed` 是 2-4），5 種都被判為無效（`pages` 或 `primed`）。資料沒有保留。

2026-12-11，加入熱讀對照之後，經 bench_lock：XFS 上同樣的 scratch 檔與假 helper，配置 u，2 個 round，每種 L_miss 事件與 storage 各 4 個樣本，加 `dispatch` 每個 k 2 個、`cfixed` 每個 (模式, N) 2 個，共 92 個，全部有效。每列 42 欄。熱讀之後 `pages` 規則仍然全部成立（第二次讀沒有讀進別的頁）。`summarize.py` 跑完全程，熱讀、頻率分布與節流三段都有輸出。資料沒有保留。

## 不在範圍內

- F（第一個 query 的固定成本）與 B-tree 讀取以外的 SQLite 成本：規格 §2 的 dT 是 baseline 與 plan 的差，兩者都付的成本互相抵消，不在模型裡，不校準。c_warm 不屬於這一類，見〈規格對齊〉第 5 項。
- s：規格 §2 不預測也不擬合，overlap、hybrid、init-lead 只登記 s = 0 與 s = 1 的區間。
- helper thread 與 query 的競爭：這是 R3 要量的，不是校準。
- Lambda：Lambda 是 held-out 平台，本草稿不碰。

---

# B. header readahead 的系統性探測（不計時）

## 目的

規格 §3：`cold_reads()` 要加入 header readahead 的效果之前，先系統性地探測它。`readaround_probe` 只看了兩個 id，各跑一次（`notes/tree-depth-baseline.md`）。本探測涵蓋每個 workload、每個 seed 的第一個查詢，以及每個會 hint 到第 1 到 12 頁的 plan。

## 事先寫下的機制假設（由 kernel 原始碼與兩次 probe 推論，沒有驗證）

- **H1**：第 1 到 4 頁都不在 cache 時，SQLite 的 16 byte header `pread` 會觸發第一次 readahead，讀進第 1 到 4 頁（4 頁的初始 window），並在第 2 頁標上 readahead 標記。scratch 檔的 `lmiss_hdr` 讀到 4 頁，與此一致。
- **H2**：SQLite 接著以 mmap 存取有標記的第 2 頁時，觸發非同步 readahead，再讀進第 5 到 12 頁。這是 baseline 查詢後看到第 1 到 12 頁駐留的原因。
- **H3**：第 2 到 4 頁有任何一頁已經被 hint 進 cache 時，header readahead 會在那一頁之前停住，不會標記第 2 頁，所以沒有 H2 的第二段。只 hint 第 1 頁時，header `pread` 命中，不觸發 readahead。

**兩種結果各代表什麼**：若 H1 到 H3 在每一格都成立，`cold_reads()` 可以用一條確定的規則取代現在的 `readaround`（第 1 頁 miss 讀進 1 到 16 頁）與 `head12`，規則由觀察到的駐留頁寫出。若有格子不符，`cold_reads()` 不能用單一規則；不符的格子依 (workload, plan, delivery) 列出，由使用者決定是改模型、改成逐格重播觀察值，還是縮小模型適用的範圍。不論哪一種，都照實回報，不調整探測再跑。

## 設計

- **cell**：workload {A, B, C, C_hit} × seed 1 到 10 × plan × delivery {perpage, coalesce} × 3 次重複。plan 是 baseline（不 hint），加上該 (workload, seed) 在 `results/unified_v7/seed<s>/*/work/hotset_<W>_orig_*.csv` 中、頁集合和第 1 到 12 頁有交集的每個 plan，加上 `layers_5`、`layers_92`。`cold_reads()` 也從這些檔案讀 plan。`layers_<N>` 沒有逐 seed 的檔案，以 classify 的 file-offset 順序取前 N 個 interior，和 `run_experiment.select_pages` 的規則相同（`layers_5` = 第 2、3、4、674、675 頁，與 batch 的檔案相同）。baseline 沒有 delivery，每個 (workload, seed) 跑 3 次。
- 目前會選進的 plan：A、B、C 是 `2d`、`2e_K10`、`2e_K500`、`2f_slru`、`2f_top14`、`2f_top28`、`layers_5`、`layers_92`；C_hit 是 `2d`、`2e_K10`、`2f_top14`、`2f_top15`、`2f_top28`、`layers_5`、`layers_92`。`leaf_freq_K10`、`leaf_rand_K10` 不碰第 1 到 12 頁，不選。共 1,980 格，順序以 seed 打亂。config hash `02c65ceb`。
- **查詢**：`workloads/workload_<w>_<s>.txt` 的第一個操作（必須是 `read`），`SELECT payload FROM items WHERE id = ?`。workload C 是 high-key 讀取，seed 3、4、8、9、10 的第一個 id 大於 `items` 的最大 id 600,000，查詢一樣從 root 走到最右邊的 leaf，回傳 SQLITE_DONE（101）而不是 SQLITE_ROW（100）。`raw.csv` 的 `step_rc` 欄記下這一點，其他回傳值會讓探測停下。（2026-12-10 第一次執行在這裡停下後補上，見下方「執行紀錄」。）
- **工具**：`model/probes/readaround_probe.c`，連結 harness 的 SQLite 3.46.1。handle 在 reset 之前開好並 prepare（mmap_size = 檔案大小，cache_size = 0）。hint 由 harness 的 warmer 送出，環境變數和 `run_experiment` 的 per-page 與 window-chunked arm 相同，送完等到全部駐留（最多 2 s）。VFS shim 在 SQLite 每次 `xRead` 與 `xFetch` 之前用 mincore 查那一頁是否駐留。
- **reset**：在 XFS 上的私有 DB 副本做單一檔案的 reset（mapping 上的 madvise COLD、PAGEOUT、DONTNEED，加上 `POSIX_FADV_DONTNEED`），不清整台機器的 cache。這和 harness 的 drop_caches 不同：drop_caches 也清掉其他 slab，但 readahead 的邏輯只看這個檔案的 page cache 與 fd 的 readahead 狀態，所以預期不影響結果（推論）。
- **記錄**（每格一列，`raw.csv`）：hint 了第 1 到 12 頁中的哪些、查詢前第 1 到 64 頁的駐留區段、存取序列（每次存取的頁與存取前是否駐留）、冷讀的頁（第一次存取時不駐留的頁）與件數、`majflt`、查詢後的駐留區段。不計時。
- **判讀**：每格把觀察到的冷讀頁與查詢後第 1 到 12 頁的駐留，和 H1 到 H3 推出的結果比對；3 次重複不一致的格子另外列出。`cold_reads()` 目前的 `readaround`、`head12`、`page` 三種規則各自在幾格與觀察相符，也一併列出。比對由 `model/costmodel.py` 做，不在探測腳本裡。

## 執行

```
python3 -I model/probes/header_ra_probe.py build      # 已做
python3 -I model/probes/header_ra_probe.py plan       # 只列 cell，不執行
scripts/bench_lock.sh python3 -I model/probes/header_ra_probe.py run
```

`run` 的拒絕條件和 A 相同（遮罩、fd 9 的鎖、未 commit、執行檔過期、DB sha256、結果目錄已存在）。輸出在 `results/<date>-<git-sha>-hdrprobe-<config-hash>/`。時間（推估）：每格開 SQLite、reset、送 hint、一次查詢，`Dump` 要等約 4,400 頁送達，約 0.05 到 0.3 秒，1,980 格合計 2 到 10 分鐘。

## 執行紀錄

- `results/2026-12-10-90de230-hdrprobe-02c65ceb/`：第一次執行，在第 2 格（C seed 9 id 606724）停下，因為 `parse()` 只接受 step_rc 100。只寫了 1 格，保留不用。修正只改 `parse()`，量法與 DESIGN 不變（config hash 相同），之後在新的 commit 重跑全部 1,980 格。判定規則 `model/probes/header_ra_judge.py` 在第一次執行前已 commit（90de230），修正沒有動它。
- `results/2026-12-10-ea3fc66-hdrprobe-02c65ceb/`：全部 1,980 格，36 秒，經 bench_lock。`judge.txt` 由執行前 commit 的判定規則產生，`posthoc.txt` 是看過 `judge.txt` 之後寫的描述（`model/probes/header_ra_posthoc.py`），不是判定。
  - V0（hint 的頁在查詢前都駐留）1,980/1,980。3 次重複之間不一致的組：0/660。255 格的第一個查詢是 C 的不存在 key（step_rc 101）。
  - 格子的分布：沒有 hint 第 1 到 4 頁 120 格；hint 第 1 到 4 頁 180 格；第 1 頁沒 hint、第 2 頁有 hint 1,680 格（其中只 hint 第 2 頁 540 格，hint 第 2 到 4 頁 1,140 格）。沒有只 hint 第 3 或第 4 頁的 plan，H3 的 m = 3、4 沒有被測到。
  - **H1 成立**：1,800/1,800。第 1 頁沒 hint 時 header `pread` 都是冷的；沒 hint 第 2 到 4 頁時，它們在存取時都已駐留。
  - **H2 成立**：120/120。第 2 頁之後對第 5 到 12 頁的存取都已駐留，查詢後第 1 到 12 頁都駐留。
  - **H3 部分不成立**：逐次存取的預測 1,860/1,860 相符，hint 第 2 頁之後沒有第 5 到 12 頁的第二段 readahead，只 hint 第 1 頁時 header `pread` 命中。但查詢後的駐留只有 1,404/1,824 相符。420 格不符，都是只 hint 第 2 頁的格子：預測查詢後只有第 1、2 頁，觀察到第 1 到 4 頁。post-hoc：只 hint 第 2 頁的 540 格裡，查詢在 header 之後還有冷讀的 432 格第 3、4 頁都駐留，沒有冷讀的 108 格都不駐留。所以第 3、4 頁不是 header `pread` 讀進來的，「readahead 在第 m 頁之前停住」對 header `pread` 本身沒有反例，但第 3、4 頁會隨後來的冷 fault 一起進來，機制不明。第 3、4 頁是兩個 index 的 root，這些查詢不會讀到，所以不影響冷讀件數。
  - `cold_reads()` 的規則，第一個查詢的冷讀件數與觀察相符的格數：`page` 1,842、`readaround` 1,944、`head12` 1,917（共 1,980）。`readaround` 不符的 36 格都在 A seed 1（id 155，leaf 是第 9 頁）：hint 第 2 頁讓第 5 到 12 頁的第二段 readahead 消失，第 9 頁變成冷讀，`readaround` 把第 1 頁的 miss 算成讀進第 1 到 16 頁，所以少算一件。post-hoc 依觀察寫出的規則（第 1 頁 miss 讀進第 1 到 4 頁，第 2 到 4 頁有 hint 時只讀第 1 頁；沒 hint 第 2 到 4 頁時碰到第 2 頁再讀進第 5 到 12 頁；其他 miss 讀進 `max(1,p-16)` 起的 32 頁）是 1,980/1,980，但這是在同一批資料上寫出的，用之前要另外驗證。

## 已做的程式檢查（不是探測）

在 XFS 上一個 10,025 頁的 scratch SQLite DB（不是 test.db，`items` 表 20,000 列），經 bench_lock 跑了三格：不 hint、以 perpage 與 coalesce hint 第 2 到 4 頁。三格都正常結束，`parse()` 解析出存取序列、冷讀頁與駐留區段。資料沒有保留。

---

# C. header 冷讀規則的 held-out 驗證（不計時）

> 2026-12-11 第 1 步停下之後的修正見 `prereg/R4-calib-amend3.md`（副本先 fsync、有效性檢查 Z：reset 後整個檔案沒有駐留頁、清掉繼承的 `WARM_*`、第 1 步的比對方式）。

## 目的

規格 §3：B 之後依觀察寫出的 header 規則（`model/probes/header_ra_posthoc.py` 的 `kernel_misses`，5a550b4），在 B 的資料上是 1,980/1,980，但那是寫規則用的資料。本節用沒用來寫規則的資料驗證它。驗證通過之前，不交給 #3 替換 `cold_reads()` 的規則。

## 受測的規則（凍結）

就是 5a550b4 的 `kernel_misses`，延伸到連續查詢時只把它的駐留集合與第 2 頁的標記從一個查詢帶到下一個：第 1 頁（header `pread`）miss 時讀進第 1 到 4 頁，第 2 到 4 頁有任何一頁已 hint 時只讀第 1 頁；第 2 到 4 頁都沒 hint 時，下一次存取第 2 頁再讀進第 5 到 12 頁；其他 miss 讀進 `max(1,p-16)` 起的 32 頁。每個查詢的路徑取它觀察到的存取中不重複的頁，依存取順序（第 1 頁，再從 root 到 leaf），與 r3 `Tree.path` 走的相同。

規則沒有寫進、但 kernel 有的機制（由 `mm/filemap.c` 推論，沒有驗證，在看資料之前寫下，只是讓不符時有地方對照，不是預測）：mmap read-around 在 window 裡第 `size - async_size` 頁標上 readahead 標記，之後碰到那一頁會再非同步讀下一個 window；`ra->mmap_miss` 累積超過 `MMAP_LOTSAMISS`（100）時，read-around 會被跳過；read-around 在檔案結尾會被截短（規則多算的頁在檔案外，不影響件數）。

## 資料（全部沒用來寫規則）

- **同樣 seed 的第 2 到第 M 個查詢**：workload {A, B, C, C_hit} × seed 1 到 10，每格在同一個 handle 上依序跑 `workloads/workload_<w>_<s>.txt` 的前 M = 100 個操作（都是 `read`，已檢查），M 取 r3 grid 的最大值。第 1 個查詢在 B 裡出現過，只用來做下面的檢查 R，不算進 held-out。
- **plan**：每個 (workload, seed) 在 v7 凍結的全部 plan，加上 `layers_5`、`layers_92`，加上 baseline。你點名的 Skel+10 是 `2e_K10`，Dump-N 是 `2f_top14`、`2f_top28`（`overall_strategies.md`），B 已經測過它們的第 1 個查詢，在這裡第 2 到 100 個查詢是 held-out。B 完全沒測過的是 `leaf_freq_K10`、`leaf_rand_K10`（C 與 C_hit），它們的第 1 個查詢也算 held-out。v7 summary 裡的 `2f_top100`、`2f_top500`、`learned_markov_*`、`lp_*`、`whole_file` 沒有凍結的 plan 檔，不納入（要納入得重新產生 plan，那是新的 plan，不在本節範圍）。
- **delivery**：只用 perpage。B 的 310 個 (workload, seed, plan) 裡，perpage 與 coalesce 的存取序列、冷讀頁與查詢後駐留全部相同。
- 3 次重複，順序以 seed 20261211 打亂。共 1,170 格 × 100 個查詢。config hash `bbc425e8`（`model/probes/header_seq_probe.py plan`）。

## 工具

- `model/probes/readaround_probe.c` 加了 `@<ids.txt>` 模式：同一個 handle 依序跑每個 id，每個查詢照 `benchmark_harness.c` 的 read op 做（`sqlite3_reset`、`clear_bindings`、`bind`、step 到 SQLITE_DONE，每列讀 blob），印出 `op <i> id=` 與 `op_done rc= rows= majflt= minflt=`。單一 id 的模式沒有改。
- `model/probes/header_seq_probe.py`：`plan` 與 `run`，拒絕條件和 B 相同（遮罩、fd 9 的鎖、未 commit、執行檔過期、DB sha256、結果目錄已存在）。reset、hint、私有副本都和 B 相同。輸出 `raw.csv`（每個 (格, 查詢) 一列：存取序列、冷讀頁與件數、rows、majflt）與 `cells.csv`（每格查詢前第 1 到 64 頁與最後的駐留區段），放在 `results/<date>-<git-sha>-hdrseq-<config-hash>/`。不計時。

## 判定（`model/probes/header_seq_judge.py`，執行前 commit）

- **有效性檢查**，任一不過就不給判定，照實回報：
  - D：資料就是登記的設計。`raw.csv` 與 `cells.csv` 的格子剛好是 `header_seq_probe.cells()` 的 1,170 格，每格的查詢 1 到 100 各一次；B 的 `raw.csv` 剛好是 B 設計的 1,980 格。所以 held-out 一定是全部 115,950 組（1,170 × 99，加上 `leaf_*` 120 格的第 1 個查詢）。2026-12-11 interrogate 發現空的或只寫了一部分的結果目錄也會判為「通過」之後加上，當時還沒有任何 C 的資料。
  - E：延伸到連續查詢的規則，在單一查詢上和 5a550b4 的 `kernel_misses` 在 B 的 1,980 格完全相同（確認受測的就是凍結的規則）。
  - V0：第 1 個查詢之前第 1 到 64 頁的駐留剛好是 hint 的頁。
  - R：B 也測過的 plan，第 1 個查詢的存取序列和 B 的 perpage 完全相同（確認新模式沒有改變第 1 個查詢的行為）。
- **判定**：held-out 的每一個 (格, 查詢)，規則預測的冷讀件數都等於觀察值，判為「通過」，否則判為「不通過」。
- 不論哪一種，都列出：不符的 (格, 查詢) 依 (workload, plan, 查詢範圍 2-10 或 11-100, 規則偏多或偏少) 分組；3 次重複不一致的組；每格在 r3 grid 的 M（1、2、5、10、20、50、100）上累積冷讀件數的最大絕對誤差，規則與 r3 的 `readaround` 各一份。
- 不在這批資料上修改規則再判定一次。

**不通過時怎麼辦（執行前登記，使用者 2026-12-11 要求）**：mmap 設定（harness，也就是 B 與 C 探測的設定）的 `cold_reads()` 改用現有三種規則中的 `readaround`：任一次 miss 讀進以該頁為中心的 32 頁（r3 的定義 `max(1,p-16)` 到 `p+15`），header 讀不另外處理。理由：(1) 規格 §3 的表格對 mmap 寫的就是「一次 major fault，讀進 32 頁 read-around window」；(2) 它就是 r3 現在的規則，`costmodel.py` 用它時，§8 的逐位元重現不需要任何規則修正的例外；(3) 在 B 的 1,980 格它相符的格數在三種裡最多（`readaround` 1,944、`head12` 1,917、`page` 1,842），但這是 B 的 in-sample 資料，只當輔助理由。`head12` 是 pread 設定（SQLite 預設）的規則，本節不探測 pread 設定，所以 pread 設定照 r3 繼續用 `head12`，不受 C 的結果影響。`page` 在 r3 的校準表裡比 v7 的 major fault 多預測約 18 倍，r3 已經不用它。
不論通過與否，判定程式都照實報告 `readaround` 的錯誤率（預測的冷讀件數和觀察不同的 (格, 查詢) 比例）：在 B（第 1 個查詢，1,980 格；已知是 36/1,980）與在 C（held-out 與 in-sample 分開）。不通過時，這些錯誤率連同不符的分組寫進報告，`cold_reads()` 的 mmap 規則維持 `readaround`，不再另寫規則；要不要另寫規則、用新的 held-out 資料驗證，由你決定。

**兩種結果各代表什麼**：通過，表示這條規則可以作為規格 §8 所說「有記錄的規則修正」交給 #3，`costmodel.py` 用它，其他格子照 §8 逐位元重現 r3。不通過，表示規則在第 1 個查詢之後或在沒看過的 plan 上不成立，不交給 #3，`cold_reads()` 照上面登記的備用規則用 `readaround`，並報告它的錯誤率。

## 執行

```
python3 -I model/probes/header_ra_probe.py build                 # 已做（改過的 readaround_probe.c）
python3 -I model/probes/header_seq_probe.py plan                 # 只列 cell，不執行
scripts/bench_lock.sh python3 -I model/probes/header_ra_probe.py run    # 1. 用新 binary 重跑 B（36 s 左右）
scripts/bench_lock.sh python3 -I model/probes/header_seq_probe.py run   # 2. C
python3 -I model/probes/header_seq_judge.py results/<C 目錄> results/<步驟 1 的 B 目錄>
```

步驟 1 是整合規則第 4 條的舊設定重跑：新 binary 的單一 id 模式在 `test.db` 上重跑 B 全部 1,980 格，`raw.csv` 要和 `results/2026-12-10-ea3fc66-hdrprobe-02c65ceb/raw.csv` 逐列相同（B 的重複之間 0 不一致）。不相同就停下回報，不跑步驟 2。時間（推估）：步驟 1 約 40 秒；步驟 2 每格多 99 個查詢，約 1 到 5 分鐘。`raw.csv` 約 12 MB（推估）。

## 執行紀錄

- 2026-12-11 步驟 1（`results/2026-12-11-6237b8a-hdrprobe-02c65ceb/`，經 bench_lock）：新 binary 重跑 B 的 1,980 格，和 ea3fc66 的 `raw.csv` 比對有 1 列不同，依登記的規則停下，沒有跑步驟 2，C 沒有資料。不同的是打亂後的第 1 格（C seed 2 `2f_top28` perpage rep 1）：原本第 26033 頁在存取時是冷的，這次已經駐留，查詢後第 24689 到 26331 頁（檔案最後約 1,640 頁）都駐留。同組另外兩次重複和原本相同。推論（沒有驗證）：探測在 `shutil.copyfile` 建立私有副本後立刻跑第 1 格，副本最後寫入的頁可能還沒寫回，`POSIX_FADV_DONTNEED` 不清除還沒寫回的頁，所以 reset 後檔尾仍然駐留；V0 只看第 1 到 64 頁，抓不到。原本的 B 同一格沒有受影響，B 的 660 組重複之間 0 不一致，所以沒有 B 受影響的跡象。等使用者決定修正與重跑的方式。
- 2026-12-11 修訂 3 之後（commit 9957860，經 bench_lock）：步驟 1（`results/2026-12-11-9957860-hdrprobe-02c65ceb/`，36 秒）在原本 B 的欄位上 1,980 列 0 列不同，reset 後整個檔案的駐留頁數全部是 0；原本 B 的第 1 格沒有差異，沒有原本 B 受還沒寫回的頁影響的跡象。步驟 2（`results/2026-12-11-9957860-hdrseq-bbc425e8/`，約 21 分鐘，推估是 1 到 5 分鐘）與判定（`judge.txt`）：D、Z、E、V0、R 全部通過；held-out 115,785/115,950 相符（165 組不符），**判定：不通過**。依登記的備用規則，mmap 設定的 `cold_reads()` 維持 r3 的 `readaround`，新規則不交給 #3。`readaround` 的錯誤率：B 36/1,980（1.82%）、C held-out 228/115,950（0.20%）、C in-sample 18/1,050（1.71%）。新規則在 C held-out 的錯誤是 165/115,950（0.14%），只描述，不改變判定。不符的 held-out 組幾乎都在第 11 到 100 個查詢、規則預測的冷讀比觀察多（B `2e_K500` 的 9 組是比觀察少）。重複之間不一致 3/390 組（C seed 9 的 `layers_5`、`leaf_freq_K10`、`leaf_rand_K10`）。

## 已做的程式檢查（不是驗證）

在 XFS 上一個 10,025 頁的 scratch SQLite DB（不是 `test.db`），經 bench_lock：ea3fc66 的舊 probe 與新 probe 在單一 id 模式的四種情況（不 hint、perpage hint 第 2 到 4 頁、不存在的 key、coalesce hint）輸出逐字相同；新模式跑 5 個查詢，`parse()` 正確分段，規則對 baseline 的預測 3、1、2、0、0 與觀察相同。判定程式在 B 的資料上 E 為 1,980/1,980；用 scratch 輸出冒充的結果目錄跑完全程，R 正確地不過、判定被保留。scratch 檔已刪除。

interrogate（2026-12-11，opus、fable、sonnet、haiku 四位 reviewer，各自在 c32e19a 的 worktree，不跑 benchmark、不碰 `test.db`）：四位都只找到同一個問題，判定程式不檢查資料是否完整，空的、只有 1 格、只有 5 格、只有第 1 個查詢、`cells.csv` 是空的、B 是空的，都印出「passed」。重跑兩個重現案例確認後加上 D。修正後，上述六種都判為「保留」（D 不過），完整的 1,170 格合成資料（觀察值照規則產生）判為「通過」，held-out 115,950/115,950。reviewer 另外檢查而沒有發現問題的：單一 id 模式和 ea3fc66 的輸出逐字相同（含不存在的 key、overflow blob）；多查詢模式第 1 個查詢的存取和單一 id 模式相同；每個查詢的步驟和 harness 的 `reset_and_bind_id` 加 `run_select_stmt` 相同；held-out 與 in-sample 的分法、plan 的頁集合、1,170 格與 config hash。他們的 worktree 在 tmpfs 上，所以真正的冷讀行為沒有測到。

---

## 已知限制

**mmap 的 `cold_reads()` 維持 readaround（r3 的 32 頁窗）**，這是 C 不通過後登記的備用規則，規則不改。在 C 的資料上它有以下誤差，只描述（`model/probes/readaround_limits.py`，輸出在 C 結果目錄的 `readaround_limits.txt`）：

- **錯誤率**：held-out 115,950 組中有 228 組（0.20%）的冷讀數和觀察不同；in-sample（query 1）是 18/1,050（1.71%）。
- **存取集中在檔案尾端時多算冷讀**：C 與 C_hit 共 156 組，全部在第 30 個查詢以後，全部是規則多算一次冷讀。多算的頁在檔案最後約 600 頁（第 25,737 到 26,307 頁），離同一格較早的冷讀 16 到 48 頁，也就是在 32 頁窗外、但 kernel 已經讀進來。每一組只差一頁，同一個 seed 的同一個查詢在 3 次重複中都出現。
- **header 範圍少算冷讀**：B 有 60 組少算，差異的頁都在第 1 到 12 頁。readaround 把第 1 頁的冷讀當成讀進 32 頁窗，但實際上 header 讀取只讀進第 1 到 4 頁，第 5 到 12 頁要等下一次碰第 2 頁才讀進（規格 §3 的 H1、H2）。另外 B 有 9 組少算、3 組多算，都在第 12 頁以後。
- **對 K（baseline 的冷讀減去 plan 的冷讀）的影響方向不固定**：比對每個 plan 格與同一次重複的 baseline，累計到 M 個查詢：
  - M ≤ 50：只有高估。A 從 M = 1 起有 18 格 K 多 1（header 範圍）。B 從 M = 10 起有 18 格多 1，M = 50 時增加到 57 格多 1、3 格多 2。
  - M = 100：A 18 格多 1，B 60 格多 1、3 格多 2，C 12 格多 1；C 另有 13 格少 1、16 格少 2。
  - C_hit 尾端的多算同時出現在 baseline 與所有 plan，在 K 裡互相抵消。C 的多算只出現在部分 plan（例如 seed 4 的 baseline 沒有），這些格的 K 偏小，省下的時間被低估。
  - 1,050 個 plan 格中，K 完全正確的格數：M ≤ 5 時 1,032 格，M = 100 時 928 格。

**已知但未解決（使用者 2026-12-11：不追查）**：

- 探測 D 的 mmap 判定是「無法判定」：sleep 100 的 50 個樣本中 21 個只讀第 1 頁、10 個讀第 1 到 4 頁、19 個「其他」（第 1 到 33 頁只有 1-2 駐留，但整個檔案有 4 頁駐留，另外 2 頁在哪裡沒有記錄）；pread 的 sleep 100 也有 3 個「其他」。
- 同樣是閒置之後的 mmap header 讀取，A 的閒置配置約 95% 讀進第 1 到 4 頁，D 的 sleep 100 只有 20%。兩者的程序不同：A 是先讓第 2 頁駐留、再空轉 10 ms、再 sleep；D 是先空轉、再送 hint 並忙著輪詢、再 sleep。這個差異是不是原因沒有測。
- 規格第七版 §3 依 D 處理：CPU 忙到第一個查詢的配置用「只讀第 1 頁」與配置 u 的 L_hdr,1；第一個查詢前有 sleep 的配置，header 給區間，不給點預測。閒置配置的 L_hdr,1 先不量，等 PI 決定配置 b 是否保留（使用者 2026-12-11）。

**修訂 5 與 async_bulk（使用者 2026-12-12）**：#3 確認論文與 R3 都沒有用 async_bulk（只有 per-page 與 window-chunked）。所以 k > 32 的 c_dispatch 不進模型；修訂 5 已經跑完的結果（`results/2026-12-12-4751e2d-ea5c186d/`，400/400 有效）保留為描述性資料。`model/costmodel.py` 只載入 A 的校準，async_bulk 與 pread 送出在模型與 in-sample 輸出中標為「不在範圍內」。保留的規則修正是「一次 hint 只讓範圍開頭的 min(k, cap) 頁駐留」，cap = `read_ahead_kb` × 1024 / 4096；main 的環境指紋（`run_experiment.system_fingerprint`）沒有 `read_ahead_kb` 欄位，所以 cap 從校準的 `env.txt` 讀，並和 in-sample 每一列 `raw.csv` 的 `ra_kb` 比對（0 列不同）。這條規則在範圍內的送法（k = 1 與 k ≤ 32 = cap）不改變任何預測，合併測試把它列為規則修正並確認 r3、r2 的輸出不變。

**hdr1 事件帶進的頁（使用者 2026-12-12，C 判定之後的決定，不是 C 判定的一部分）**：`model/costmodel.py` 原本在 `readaround` 與 `head12` 下把 hdr1 事件（第 1 頁是冷的、第 2 頁已駐留）當成讀進整個窗（第 1 到 16 頁、第 1 到 12 頁），和規格 §3「只讀第 1 頁」不一致。現在 hdr1 事件在每一種頁規則下都只讓第 1 頁駐留；mmap 其他冷讀仍是 `readaround`，pread 仍是 `head12`。登記、證據與受影響的 r3 輸出格（含原值與新值）在 `prereg/R4-costmodel-hdr1.md`。

## 規格對齊（`notes/costmodel-spec.md`，main f33edac，2026-12-11 逐條對照）

1. **L_miss 的單位**：規格 §2 是「一次冷讀事件的時間，依 §3 的 storage 定義（一次事件，不是一頁）」。§3 把 header 讀分成三種事件，§4 要求前兩種分開量。所以 L_hdr,4 與 L_hdr,1 是 L_miss 在 header 事件上的兩種，不是另一個參數；本草稿保留這兩個名字只為了和 calib 的量名對應。已對齊。
2. **c_dispatch 的形式**：規格 §2 是「一次 hint 呼叫在 fill 非同步時佔住呼叫者的時間，在冷檔案上量，依 hint 形式（每次呼叫的頁數）」，N(P) 是呼叫次數，一次涵蓋 k 頁的 chunked hint 算一次。所以 c_dispatch 依 k 分格（k ∈ {1, 8, 32}），D = c_fixed + N·c_dispatch(k)。a + b·k 只是描述用的 fit，不進模型。不含讀 page list（歸 c_fixed）。已對齊。
3. **mmap 的 dispatch**：規格 §4 依工作站存在的 storage（mmap、pread）與 R3 的 CPU 配置分格，沒有 `madvise` 的 hint 形式；工作站 harness 兩種 storage 都用 `posix_fadvise`。本草稿不加 `madvise` 格。已對齊。
4. **名稱對應**：規格的 L_miss 對應 R3 的 c_miss；規格的 D(P) 對應 R3 的 D(mode)，但規格的 D 由 c_fixed、N、c_dispatch 組成，來自 microbenchmark，不從 v7 的 e2e 計時算；R3 的 F 與 c_warm 在規格的 dT 裡抵消，不出現；`cold_reads()` 對應規格 §3 的 `cold_reads(storage, plan, paths)`；`cum_latency()` 與 `Costs` 是 r3 腳本內部的名字，規格沒有規定，`model/costmodel.py` 用規格的符號。已對齊。
5. **哪些量由 microbenchmark 校準**：L_miss（含兩種 header 冷讀）、c_dispatch、c_fixed（規格 §2、§4），以及 c_warm。K 來自 `cold_reads()` 的重播，不校準；s 不擬合；F 不在模型裡。U_sync 在工作站是 0。
   **c_warm**（使用者 2026-12-11，修訂 2）：每避免一次冷讀所省下的時間是 L_miss − c_warm，而 c_warm 是「第一次碰已在 cache 的頁」（`warm_page` 對一般頁、`warm_hdr` 對 header 讀；每個樣本重新開檔、重新 map，以另一個 fd 送 `WILLNEED` 把那一頁讀進來，空轉、等待後單獨計時第一次讀取）。被避免的冷讀並不是不讀，而是變成這種讀取，所以 c_warm 不是在 dT 裡抵消，而是包進每次省下的時間：dT = K·(L_miss − c_warm) − s·D，每一種冷讀事件用對應的 c_warm。「緊接著重讀」（`t_warm_ns`）保留為描述欄位，不進模型。這和規格 §2 寫的 K·L_miss 不同；規格要不要跟著改由你決定。R3 的 c_warm 是 Dump 的每查詢平均時間，從 v7 算出，和這裡的 c_warm 不是同一個量。

另外與 A 有關的規格條文：§4 每個樣本記錄頻率與 cgroup 節流計數（已做）；§4 v7 只在校準之後當 in-sample 診斷，標明，不回饋到參數（統計量一節已寫）；§4 v7 的 `majflt` 不當 miss 數（本草稿不用）；§3 新的 header 規則要先通過事先登記的驗證（C）才用在 `cold_reads()`；§8 `costmodel.py` 和 r3、r2 腳本的輸出逐位元相同，除了有記錄的規則修正所解釋的格子。

## 待核准

1. ~~A 的量法~~ 2026-12-11 核准，加上熱讀對照後執行。原文：A 的量法，包括 L_hdr,4 與 L_hdr,1、c_fixed、u_w100 與 u_w200、逐樣本的頻率與閒置時間、逐頁的有效性規則 `pages` 與 `primed`。
2. A 的樣本數（每格 300 與 50，共 12,500 個樣本、70 格；修訂 1 改為 100 格，修訂 2 改為 15,500 個樣本、120 格）、5% 的精確度目標，與 67 到 108 分鐘的推估時間。
3. ~~B 的設計與事先寫下的 H1 到 H3。~~ 2026-12-10 核准並執行，結果 2026-12-11 接受。第 3、4 頁的機制不追，維持描述性紀錄（使用者 2026-12-11）。
4. R3 配置 b 的空轉問題：R3 的 harness 是否要改成配置 b 不空轉，或把空轉的節流也當成情境的一部分。這一點等 PI 決定，本草稿只量。
5. ~~C 的設計~~ 2026-12-11 核准，加上不通過時的備用規則後執行。原文：C 的設計、受測規則的凍結方式、有效性檢查 E、V0、R 與判定規則，以及執行步驟 1 的舊設定重跑。
6. 探測 D（`prereg/R4-calib-D.md`）：L_hdr,1 隨 hint 之後經過的時間還是閒置後的 CPU 狀態而變。判定規則已 commit，等核准後經 bench_lock 執行（使用者 2026-12-11）。L_hdr,1 在此之前不用配置 u 的值，也不記為缺值。

### 探測 D 執行紀錄

- 2026-12-11（commit ae4f160，`results/2026-12-11-ae4f160-hdr1delay-88d934c3/`，經 bench_lock，10:12Z 到 10:14Z，約 1.5 分鐘，推估是 5 到 9 分鐘）：700/700 個樣本，全部有效。D、N、F_busy、I_busy、I_sleep 全部通過。**判定：兩個 storage 不同，沒有整體判定**：pread 是「CPU 狀態」（sleep 100 的 p4 是 0.94，忙等每個 d 都是 0）；mmap「無法判定」（sleep 100 的 p4 是 0.20，沒有達到 0.50；忙等每個 d 都是 0）。兩個 storage 的忙等格（d 到 100 ms）都是 50/50 只讀第 1 頁。mmap sleep 100 的 50 個樣本：21 個 P1、10 個 P4、19 個「其他」（第 1 到 33 頁是 1-2，但整個檔案有 4 頁駐留）；pread sleep 100 有 3 個這種「其他」。另外 2 頁在哪裡沒有記錄，不追。
- 延遲（描述，修訂 1）：d ≤ 10 時每格中位數 56.4 到 57.3 µs，和等法無關。d = 100 時，忙等兩格中位數都是 63.6 µs，sleep 兩格約 105.5 與 105.8 µs，中位數跟等法有關。d = 100 時四格都有 4 到 8 個樣本超過 500 µs（約 1.1 到 1.7 ms），忙等也有，所以這個尾端跟 d 有關、跟等法無關。
