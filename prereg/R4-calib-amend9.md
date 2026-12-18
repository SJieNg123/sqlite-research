# R4-calib 修訂 9：閒置配置的 L_hdr,1，依實際讀進的頁分類

> 修訂 `prereg/R4-calib.md` 與修訂 1 到 8，原檔不修改。寫於 2026-12-19，使用者核准。執行前 commit（含判定與有效性規則），經 bench_lock 執行。

## 為什麼

PI 2026-12-18 的決定第 4 項：配置 b（CPUQuota 7%）保留，並和新的 final-batch 對照組 u_w200（閒置 200 ms，沒有配額）比較；第 5 項：不重跑已完成的校準（不禁止新的校準）。A 在閒置配置（u_w100、u_w200、b100、b14）量 `lmiss_hdr1` 時，大多數樣本讀進第 1 到 4 頁，不符合 A 的 `pages` 規則（只能讀第 1 頁），所以這些格子沒有校準值；`model/costmodel.py` 對會先閒置的配置只給 header 區間，而「只讀第 1 頁」那一端一直是「未校準」（使用者 2026-12-11 的決定，等 PI 決定配置 b）。探測 D 顯示閒置後的 header 讀取不是固定一種結果（規格 §3）。本修訂在 u_w200、b100、b14 補量 L_hdr,1，不要求固定結果，改成依實際讀進的頁分類，兩種結果各自報成本與出現比例。

## 量什麼

- 量名 `lmiss_hdr1`，量法和 A 完全相同（`model/microbench/calib.c`）：開檔（storage mmap 保留 mapping），reset，確認整個檔案沒有駐留頁；從另一個 open file 對第 2 頁送 `POSIX_FADV_WILLNEED` 並等它駐留，記下第 1 到 33 頁的駐留範圍（`primed`）；空轉 10 ms；睡 wait_ms；計時一次 offset 24 的 16 byte `pread`；記錄讀後第 1 到 33 頁的駐留範圍（`post_pages`）與整個檔案的駐留頁數（`post_file`）、頻率、cgroup 節流計數、閒置時間等，和 A 相同。
- 配置：u_w200、b100、b14，參數和 A 相同（wait_ms 200、100、100；b100、b14 在 `systemd-run --user --scope` 內，CPUQuota 7%，週期 100 ms 與 10 ms）。CPU 10。
- storage：mmap、pread。
- 每格 300 個樣本（每 round 每格 30 個，10 round），和 A 的 `lmiss_hdr1` 相同；共 6 格、1,800 個樣本。設計在 `model/microbench/run_calib.py` 的 `AMEND9`，seed 2026121909，config hash `e523dd4d`。推估 30 到 45 分鐘（猜測：A 平均每樣本約 0.6 s，這裡每個樣本都有 100 到 200 ms 的等待）。

## 有效性

A 的 `lmiss_hdr1` 規則中，除了 `pages` 以外全部照用：`rc`、`cold`（reset 後整個檔案沒有駐留頁）、`cpu_max`、`primed`（第 2 頁駐留之後第 1 到 33 頁剛好是 2-2）、`minflt`（0）、`freq`（三次讀數都大於 0）。`pages`（只能讀第 1 頁）不適用，改成下面的分類。

## 分類（取代 `pages`）

每個有效樣本依讀後的駐留分類：

- **page1**（只讀第 1 頁）：第 1 到 33 頁是 `1-2`，整個檔案 2 頁。
- **pages1to4**（讀第 1 到 4 頁）：第 1 到 33 頁是 `1-4`，整個檔案 4 頁。
- **other**：其他（例如探測 D 看到的「第 1 到 33 頁是 1-2，整個檔案 4 頁」）。照實計數並列出，不計成本，不進模型。

`summarize.py` 把有效樣本依分類改名成 `lmiss_hdr1_p1`、`lmiss_hdr1_p4`、`lmiss_hdr1_other`，所以主表每一類各有中位數與 CI；另有一段 `# L_hdr,1 by outcome` 列出每個 (storage, 配置) 的有效數、三類的個數與比例、page1 與 pages1to4 的中位數與 CI。

## 判定（校準值怎麼用）

- 每一類的成本是該類有效樣本 `t_ns` 的中位數；CI 是以 round 為單位的 cluster bootstrap（10,000 次）；半寬 ≤ 5% 的目標照實報告，沒達到也不追加樣本（和 A 相同）。
- `model/costmodel.py`：會先閒置的配置（u_w200、b100、b14），header 區間的兩端改用本修訂的值：hdr1 事件「只讀第 1 頁」那一端的 L 用該 (storage, 配置) 的 page1 成本，「讀第 1 到 4 頁」那一端用 pages1to4 成本；c_warm 不變（`warm_hdr`）。某一類在某格沒有任何有效樣本時，那一端維持「未校準」（None），不拿別的值代替（不拿 A 的 `lmiss_hdr4`、不拿配置 u 的 L_hdr,1、不拿另一類）。只要有一個有效樣本就用它的中位數，並在報告中標明樣本數。u_w100 不在本修訂內，維持原狀。
- 依 A 的資料預期（不是本修訂的結果）：page1 在 mmap 約 2%、pread 不到 1%，所以 page1 那一端可能只有個位數樣本，甚至 0 個；照實報告，不追加樣本。

## 執行

```
python3 model/microbench/run_calib.py build
python3 -I model/microbench/run_calib.py --design amend9 plan
BENCH_LOCK_WAIT=7200 scripts/bench_lock.sh python3 -I model/microbench/run_calib.py --design amend9 run
python3 -I model/microbench/summarize.py results/<dir> > results/<dir>/calibration.tsv
```

## 已做的程式檢查（不是量測）

2026-12-19：
- `summarize.py` 的分類用 A 在 u_w200、b100、b14 的 1,800 個 `lmiss_hdr1` 列跑過（暫存目錄，標成本修訂的 config hash，只為檢查程式，不是本修訂的結果）：分類、改名、主表與 `# L_hdr,1 by outcome` 一段都有輸出，A 的 `minflt` 規則仍然擋下少數樣本。A、修訂 5 到 8 的 config hash 不變，`summarize.py` 在它們結果目錄上的輸出和已 commit 的 `calibration.tsv` 逐位元相同。
- 經 bench_lock，XFS 上 200 MB 隨機 scratch 檔（不是 `test.db`）、假 helper（只對 scratch 檔 `fsync` 與 `POSIX_FADV_DONTNEED`），`calib` 在 u_w200（直接執行，wait 200 ms）與 b100（真的 `systemd-run` scope，CPUQuota 7%、週期 100 ms）各跑 mmap、pread 各 3 個樣本：`primed` 全部 2-2；閒置時間 u_w200 約 200 ms、b100 約 192 ms；b100 的 `cpu_max` 是 `7000 100000`；分類得到 pages1to4 與 other 兩類（scratch 的數字不是量測，不引用）；`minflt` 規則擋下 2 個樣本。資料沒有保留。
