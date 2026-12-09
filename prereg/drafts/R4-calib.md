> **DRAFT. 不算登記。** 這份草稿放在 `prereg/drafts/`，可以修改。核准後另存為 `prereg/R4-calib.md` 並 commit，之後不再修改，然後才執行。

# R4-calib：#4 cost model 的工作站校準（L_miss 與 c_dispatch）

> 起草：2026-12-10。branch `r4-costmodel`（自 `main` c7a55dc 分出）。DB `pipeline/preparation/layout_rewriter/runs/test.db`（sha256 `2504a6b1…`，26,331 頁）。
> 依據：#4 規格 §4。依 2026-12-10 的指示：L_miss 與 c_dispatch 只能用工作站的 microbenchmark 校準，不能用任何 batch 的結果。規格檔 `notes/costmodel-spec.md` 還沒有進 repo，所以下面兩個量的定義是本草稿的假設，規格進來後逐條對照（見〈待規格對齊〉）。

## 目的

量出 #4 cost model 的兩個參數，供 `model/costmodel.py` 重算 R3 的預測（`prereg/drafts/R3.md`〈預測〉的順序第 1 步）。這是校準，不是假設檢驗：沒有方向預測，也沒有 margin。事先固定的是量法、樣本數、有效性規則與統計量；結果不論落在哪裡都照登記的方式回報，不追加樣本。

## 量什麼

| 量 | 定義（假設，待規格對齊） | 參數 |
|---|---|---|
| **L_miss** | request path 上一次冷讀的延遲。`mmap`：從新建的 mapping 讀一個冷頁的一個 byte（一次 major fault，觸發 32 頁 read-around）。`pread`：對冷頁做一次 4 KB `pread`。只計這一個操作。 | storage × CPU 配置 |
| **c_dispatch** | 送一次 `POSIX_FADV_WILLNEED` hint 的成本。冷檔案上依位址遞增送 n 次，每次 k 頁，n·k = 4,096 頁；計整個迴圈，除以 n。同時記錄第 j = 1、2、4、…、n 次時的累計時間，看佇列變深之後單次成本是否改變。 | k ∈ {1, 8, 32} × storage × CPU 配置 |

- k = 1 是 per-page 送法，k = 32 是 chunked 的上限 W，k = 8 是中間點。每個 (storage, CPU 配置) 對三個中位數做最小平方，per-call = a + b·k：a 是每次呼叫的固定成本，b 是每頁的成本。cost model 要用哪一種形式，由規格決定。
- 4,096 頁接近 `Dump` 的大小（約 4,400 頁），讓佇列深度和實際送 `Dump` 時同一個數量級。
- **c_dispatch 為什麼也分 storage**：工作站上兩種設定都用同一個 `posix_fadvise` 送 hint（`warmer.c`），差別只在送的時候檔案有沒有被 map（`harness` 設定有 SQLite 的 mapping）。預期兩者相同，等於一組重複量測。如果規格把 mmap 的 dispatch 定義成 `madvise(MADV_WILLNEED)`，要另外加一格。
- 頁的位置：以 seed 決定的均勻隨機頁，避開檔頭的 1 到 12 頁，`lmiss` 的 32 頁 window 必須完整落在檔內；`dispatch` 的 n 個區段以 k 頁對齊、互不重疊。**不用** unified_v7 的凍結頁集合，避免從任何 batch 取東西。

## CPU 配置

query 用的核心和 R3 一樣，都是 CPU 10。整個程序經 `scripts/bench_lock.sh`（`taskset -c 8-15`），`calib` 自己 `sched_setaffinity` 到 10，失敗就停止。

| 配置 | 限制 | 空轉之後的等待 | 用途 |
|---|---|---|---|
| **u** | 無 | 0 | 不限 CPU。與現行 harness 相同：空轉後立刻執行。 |
| **u_wait** | 無 | 100 ms | **對照組（本草稿新增）**：和 b 一樣等 100 ms，但沒有配額。用來把「等待讓頻率掉下來」和「配額」兩個效果分開。 |
| **b100** | `systemd-run --user --scope -p CPUQuota=7% -p CPUQuotaPeriodSec=100ms`，`cpu.max` 必須是 `7000 100000` | 100 ms | 最接近 Lambda 128 MB |
| **b14** | 同上，以 `CPUQuotaPeriodSec=10ms` 請求，`cpu.max` 必須是 `1000 14285`（14.3 ms） | 100 ms | 週期的敏感度 |

**加 u_wait 的原因（程式檢查時看到的）**：在 b100 下，10 ms 的空轉用完 7 ms 配額後被節流約 93 ms；在 b14 下約 13 ms。所以配置 b 下空轉沒辦法讓核心維持高頻，計時開始時核心已經停了約 100 ms。這台機器的 cpufreq 是 `amd-pstate-epp`，governor `powersave`，EPP `balance_performance`，閒置時頻率會降。沒有 u_wait，就分不出 b 與 u 的差距有多少來自配額本身。R3 的配置 b 有同樣的問題，R3 的設計要一起看（見〈待核准〉第 3 項）。

## 每個樣本的程序（照 `benchmark_harness` 的順序）

1. 開檔；`mmap` storage 同時建立整個檔案的 mapping（如同 SQLite 的 mmap）。handle 在 reset 之前就開好，與 harness 相同。每個樣本都重新開檔，所以檔案的 readahead 狀態也是新的；同一個 mapping 累積太多 miss 之後，kernel 會關掉 mmap read-around。
2. reset：對 mapping 做 `MADV_COLD`、`MADV_PAGEOUT`、`MADV_DONTNEED`，然後執行 `/usr/local/sbin/drop-caches`（sync 加上整台機器的 drop_caches，和 harness 相同）。
3. 檢查：整個檔案的駐留頁數必須是 0（mincore）。
4. 空轉 10 ms（wall clock，和 harness 的 `spin_warm_cpu` 相同），再依配置等 0 或 100 ms。
5. 計時區段：`CLOCK_MONOTONIC`，前後讀 `getrusage` 與 scope 的 `cpu.stat`。
6. 機制檢查（計時之後）：`lmiss` 記錄 32 頁 window 的駐留頁數；`dispatch` 每 1 ms 用 mincore 檢查一次，直到所有 hint 的頁都駐留或超過 2 s，記錄送達頁數與等待時間；兩者都記錄整個檔案的駐留頁數。
7. `pread` storage 在第 4、5 步不保留 mapping，檢查時才臨時 map。

## 樣本與輪替

- 10 個 round。每個 round 內，4 種配置依 seed 決定的順序各跑一個 `calib` process（共 40 個）。每個 process 跑 90 個樣本、順序打亂：`lmiss` 每種 storage 30 個；`dispatch` 每個 (storage, k) 5 個。
- 每格的樣本數：`lmiss` 300，`dispatch` 50。共 32 格、3,600 個樣本。
- 時間（猜測，沒有量過）：每個樣本 0.25 到 0.6 秒，大部分是 reset，合計 15 到 36 分鐘。
- 這台機器有其他使用者的工作。開始與結束時記錄 load，drop_caches 會清掉整台機器的 cache，和 harness 每個 run 的做法相同。

## 有效性（不過就丟掉該樣本，依原因回報件數）

- `rc`：計時的 syscall 或讀取沒有錯誤。
- `cold`：計時前整個檔案沒有任何駐留頁。
- `cpu_max`：b100、b14 的 scope `cpu.max` 等於登記值。
- `fault`：mmap 的 `lmiss` 剛好一次 major fault。
- `delivered`：`dispatch` 的所有頁在 2 s 內都駐留。

## 統計量（`model/microbench/summarize.py`，事先固定）

- **L_miss** = 每格有效樣本的中位數（µs）。**c_dispatch** = 每格 t / n 的中位數（µs 每次呼叫），每頁成本再除以 k；另外列出上面的 a + b·k fit。
- 95% CI：以 round 為單位的 cluster bootstrap（重抽 round、合併樣本、取中位數），10,000 次。
- 精確度目標：半寬 ≤ 中位數的 5%。沒達到的格子照實回報，不追加樣本。
- 描述用、不判定：throttled 的樣本比例、`lmiss` 後的 window 駐留頁數、每個 checkpoint j 的單次成本。

## 輸出

`results/<date>-<git-sha>-<config-hash>/`（只新增，不覆寫）：`env.txt`（git sha、config hash、設計常數、calib 原始碼與執行檔的 sha256、DB sha256、kernel、governor、EPP、NVMe 型號、`nr_requests`、`read_ahead_kb`、systemd 版本、開始與結束的 load）、`plans/`（每個 process 的樣本清單）、`raw.csv`（每個樣本一列）。`summarize.py` 的輸出存成同一目錄下的 `calibration.tsv`。目前設計的 config hash 是 `0c06e682`。

## 執行

```
python3 model/microbench/run_calib.py build
python3 -I model/microbench/run_calib.py plan          # 只印排程，不量
scripts/bench_lock.sh python3 -I model/microbench/run_calib.py run
python3 -I model/microbench/summarize.py results/<dir> > results/<dir>/calibration.tsv
```

`run` 在以下情況拒絕開始：CPU 遮罩不是 8 到 15、沒有持有 bench lock、working tree 有未 commit 的改動、執行檔比原始碼舊、drop-caches helper 不存在或不是 setuid、DB 的 sha256 不符，或結果目錄已經存在。

## 已做的程式檢查（不是量測，資料沒有保留）

- `calib` 以 `-Wall -Wextra` 編譯，沒有警告。
- 在 gitignore 的 build 目錄放一個 16 MB 的隨機檔，helper 換成只對該檔做 `fsync` 與 `POSIX_FADV_DONTNEED` 的腳本，不清整台機器的 cache，也不碰 DB；經 bench_lock 跑兩種量、兩種 storage、三種 k。每個樣本計時前的駐留頁數都是 0；mmap 的 `lmiss` 一次 major fault、window 駐留 32 頁；pread 的 `lmiss` 只讀進 1 頁；所有 hint 在 1 ms 內送達。
- 在 b100、b14 的 scope 裡各跑一次：affinity 有傳進 scope，`cpu.max` 讀到 `7000 100000` 與 `1000 14285`，計時區段內沒有被節流，空轉的節流見〈CPU 配置〉。
- `summarize.py` 用人造的 `raw.csv`（依實際排程產生）跑過：故意放進去的 41 個 cold 失敗全部被排除，fit 還原出人造資料的 a、b。

## 不在範圍內

- c_warm、F（第一個 query 的固定成本）與 B-tree 讀取以外的 SQLite 成本：規格 §4 是否也要求 microbenchmark，待規格對齊。
- helper thread 與 query 的競爭：這是 R3 要量的，不是校準。
- Lambda：Lambda 是 held-out 平台，本草稿不碰。squashfs 的 L_miss 由 #4 依規格另外處理。

## 待規格對齊（`notes/costmodel-spec.md` 進 repo 後逐條對照）

1. L_miss 的定義：一次 fault 或 pread 的整段延遲（本草稿），還是每頁的讀取時間？mmap 的一次 miss 會讀 32 頁。
2. c_dispatch 的形式：每次呼叫一個常數，還是 a + b·k？
3. mmap 的 dispatch 是 `posix_fadvise`（工作站 harness，本草稿）還是 `madvise`？
4. 名稱：規格裡的名稱與 R3 的 c_miss、D、F、c_warm，以及 `cold_reads()`、`cum_latency()`、`Costs`。
5. c_warm 與 F 要不要也由 microbenchmark 校準。

## 待核准

1. 本量法，包括新增的 u_wait 對照組。
2. 樣本數（每格 300 與 50）與 5% 的精確度目標。
3. R3 配置 b 的空轉問題：R3 的 harness 是否要改成配置 b 不空轉，或把空轉的節流也當成情境的一部分。這一點等 PI 決定，本草稿只量。
