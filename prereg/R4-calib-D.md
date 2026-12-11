# R4-calib 探測 D：L_hdr,1 隨「hint 之後經過的時間」還是「閒置後的 CPU 狀態」而變

> 新的登記，不修改 `prereg/R4-calib.md` 與修訂 1 到 4。寫於 2026-12-11，依使用者 2026-12-11 的要求。判定規則與程式在執行前 commit，交使用者核准後才經 bench_lock 執行。還沒有任何 `test.db` 上的資料。

## 為什麼

A（`results/2026-12-11-46e7a4a-235199cd/`）的 `lmiss_hdr1` 是 header 的 16 byte `pread`（offset 24），計時前只有第 2 頁駐留（`primed` 全部是 2-2）：

- 配置 u：讀完後第 1 到 2 頁駐留，只讀進第 1 頁（約 61 µs）。這一格 296/300 與 299/300 個樣本有效。
- u_w100、u_w200、b100、b14：大多數樣本讀完後第 1 到 4 頁駐留（約 106 µs），依登記的 `pages` 規則判為無效，每格只剩 0 到 8 個有效樣本。

A 裡這兩個因素一起變：有閒置的配置，hint 之後到 header 讀取的時間比較長（約 110 到 210 ms，u 約 10 ms），而且計時前 CPU 閒置過、頻率掉到 624 MHz。D 把它們分開。

## 問題（不預設方向）

page 2 已駐留時，header 讀取讀進「只有第 1 頁」還是「第 1 到 4 頁」，是由 hint 之後經過的時間決定，還是由計時前 CPU 是否閒置決定？

這裡的「時間」包括磁碟沒有 I/O 的時間：兩種等法的 d 相同，所以裝置閒置的時間也相同。「CPU 狀態」指核心在 d 之內是否閒置（頻率、idle state），其他與 d 等長的因素在兩種等法之間相同。

## 量法（`model/probes/hdr1_delay_probe.c`，`model/probes/hdr1_delay_run.py`）

每個樣本，照 calib 的 `lmiss_hdr1`，改動的只有 hint 與讀取之間的部分：

1. 開 `test.db`（storage mmap 全程保留一個 mapping，pread 不保留，和 calib 相同），reset 照 calib（`MADV_COLD`、`MADV_PAGEOUT`、`MADV_DONTNEED`，再執行 drop-caches helper），數整個檔案的駐留頁數（必須是 0）。
2. 空轉 10 ms（和 calib 的 spin 相同），讓 hint 時核心是忙的。
3. 從另一個 open file 對第 2 頁送 `POSIX_FADV_WILLNEED`（和 warmer 相同），然後忙著輪詢 `mincore`（不 sleep），直到第 2 頁駐留；記下第 1 到 33 頁的駐留範圍（必須是 2-2）。
4. 等 d：**忙等**（空轉，頻率保持高檔）或 **sleep**（`clock_nanosleep`，核心閒置），d ∈ {1, 10, 100} ms。d = 0 不等，兩種等法相同，所以只有一格（`none`）。
5. 讀 `scaling_cur_freq`，計時一次 header 的 16 byte `pread`（offset 24），再讀一次頻率。
6. 記下第 1 到 33 頁的駐留範圍，以及整個檔案的駐留頁數。

每個樣本記錄：讀進了哪些頁、耗時 `t_ns`、hint 時、計時前、計時後的頻率、hint 到第 2 頁駐留的時間、hint 到讀取的時間、等待的 wall time 與其中的閒置時間（wall time 減掉 thread CPU time）、`majflt`、`minflt`。

**格與樣本數**：storage {mmap, pread} × 等法與 d {none 0、busy 1、busy 10、busy 100、sleep 1、sleep 10、sleep 100}，共 14 格，每格 50 個樣本，共 700 個。5 個 round，每個 round 一個 process，每格 10 個樣本，順序以 seed 20261212 打亂。CPU 10（和 A 相同），不加配額。config hash `88d934c3`。推估 5 到 9 分鐘（沒有量過）。

## 有效性（不過就丟掉該樣本，依原因回報件數）

- `rc`：`pread` 讀到 16 byte。
- `cold`：reset 後整個檔案沒有駐留頁。
- `primed`：第 2 頁駐留之後，第 1 到 33 頁剛好是 2-2。
- `freq`：三次頻率讀數都大於 0。

## 結果分類

- **P1**：讀完後第 1 到 33 頁是 1-2，整個檔案 2 頁（只讀進第 1 頁）。
- **P4**：讀完後是 1-4，整個檔案 4 頁（讀進第 1 到 4 頁）。
- **其他**：照實計數並列出。

## 有效性檢查（不過就不給該 storage 判定）

- **D**：`raw.csv` 剛好是設計的 700 個樣本（每個 idx 一次，每格 50 個）。
- **N**：該 storage 每一格至少 80% 的樣本有效。
- **F_busy**：none 0、busy 1、busy 10、busy 100 各格計時前頻率的中位數都 ≥ 4,000 MHz。
- **I_busy**：busy 1、busy 10、busy 100 各格閒置時間的中位數都 ≤ 500 µs。
- **I_sleep**：sleep 100 閒置時間的中位數 ≥ 90,000 µs。只有「CPU 狀態」與「沒有重現」兩種判定需要它。sleep 格的頻率只描述，不當檢查：剛醒來時讀到的 `scaling_cur_freq` 可能是閒置的值，也可能已經拉高（A 的 u_w100：p50 624、p90 3629 MHz；下面的程式檢查也讀到過 3,626 MHz）。

## 判定（`model/probes/hdr1_delay_judge.py`，執行前 commit）

每個 storage 分開判定。p4(等法, d) 是有效樣本中 P4 的比例，base = p4(none, 0)：

- base 必須 ≤ 0.15（d = 0 時只讀第 1 頁，和 A 的配置 u 相同），否則判「無法判定：d = 0 不同」。
- 「會變」：p4(等法, 100) − base ≥ 0.50。
- 「不變」：d ∈ {1, 10, 100} 每一個都 |p4(等法, d) − base| ≤ 0.15。
- **時間造成的**：忙等會變（使用者：忙等時也會隨 d 從只讀第 1 頁變成讀第 1 到 4 頁）。需要 F_busy、I_busy。
- **CPU 狀態造成的**：忙等不變，而 sleep 會變（使用者：只有 sleep 會變）。需要 F_busy、I_busy、I_sleep。
- **沒有重現**：兩種等法都不變。需要 F_busy、I_busy、I_sleep。
- 其他情況：**無法判定**，照實列出各格的比例。

兩個 storage 判定相同就是整體的判定；不同就各自列出，不給整體判定。

其他輸出（各格的耗時、頻率、hint 之後經過的時間、閒置時間、「其他」結果）只描述，不改變判定。D 的耗時不當校準值，不進模型；判定之後 L_hdr,1 怎麼處理由使用者決定。

## 執行

```
python3 model/probes/hdr1_delay_run.py build
python3 -I model/probes/hdr1_delay_run.py plan
BENCH_LOCK_WAIT=7200 scripts/bench_lock.sh python3 -I model/probes/hdr1_delay_run.py run
python3 -I model/probes/hdr1_delay_judge.py results/<date>-<sha>-hdr1delay-88d934c3
```

結果目錄 `results/<date>-<git-sha>-hdr1delay-88d934c3/`：`env.txt`、`fingerprint.txt`（main 的 `write_fingerprint`，開始、每個 process 前後、結束）、`plans/`、`raw.csv`、`judge.txt`。`run` 的拒絕條件和 A 相同：CPU 遮罩不是 8 到 15、沒有持有 bench lock、有未 commit 的改動、binary 比原始碼舊、helper 不是 setuid、DB 的 sha256 不符、結果目錄已經存在。排隊等 bench lock，不搶。

## 已做的程式檢查（不是量測）

2026-12-11，經 bench_lock（約 10 秒）：
- probe 以 `-Wall -Wextra` 編譯，沒有警告。
- XFS 上 20 MB 的隨機 scratch 檔（不是 `test.db`），假 helper 只對 scratch 檔做 `fsync` 與 `POSIX_FADV_DONTNEED`；14 格各 2 個樣本，共 28 個，全部有效：reset 後駐留 0 頁，`primed` 全部是 2-2，忙等的閒置時間 0.4 到 28 µs，sleep 的閒置時間約等於 d，忙等時頻率 4,368 到 5,442 MHz。資料沒有保留。
- **揭露**：這 28 個 scratch 樣本已經顯示了結果。sleep 100 的 4 個樣本都是 P4，其他 24 個都是 P1；d = 100 時兩種等法的耗時都約 1.2 到 1.3 ms，d ≤ 10 時約 55 到 65 µs。判定的門檻（0.15、0.50、0.15、80%、4,000 MHz、500 µs）是看到這些樣本之前寫的。看到之後只改了一處：sleep 的檢查原本是「sleep 100 頻率中位數 ≤ 2,000 MHz」，改成閒置時間 I_sleep，因為 scratch 的 pread sleep 100 讀到 3,626 MHz，而頻率讀數不能證明核心有沒有閒置。這處改動不影響 P1、P4 的分類與門檻。
- 判定程式用 7 組合成的完整資料（各 700 個樣本）測過：時間、CPU 狀態、沒有重現、無法判定、d = 0 不同、F_busy 不過、I_sleep 不過，7 組都判對。在上面 28 個樣本上判為保留（D、N 不過）。
