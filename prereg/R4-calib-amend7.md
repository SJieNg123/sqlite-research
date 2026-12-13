# R4-calib 修訂 7：Lambda R2 handler 送出路徑的 c_fixed

> **草稿，未登記。** 使用者審閱後才 commit 為登記版本；登記之前不在 `test.db` 上執行。
> 修訂 `prereg/R4-calib.md` 與修訂 1 到 6，原檔不修改。寫於 2026-12-14，branch `r4-costmodel-a7`（自 ffd12bd）。執行前 commit（含判定與有效性規則），經 bench_lock 執行。

## 為什麼

規格第十二版 §5：Lambda 的 c_fixed 和工作站一樣，要在實際送出 hint 的程式路徑上量。Lambda 上這條路徑是 R2 handler（`deployment/lambda/r2/handler.py` 與 `deliver.c`），不是工作站的 warmer。A 的 c_fixed 量的是 warmer（讀 page list 檔、fork 一個 C 程式），所以 `model/costmodel.py` 目前給 Lambda 的 c_fixed 區間用錯了程式路徑。本修訂在工作站上執行 r2-lambda 固定 commit 的 handler 程式碼，配置 u、b100、b14，Lambda 的區間是三者的最小值與最大值（規格 §5）。

## 量什麼

- **程式碼**：r2-lambda 的 commit `3f7da386ee555948a621c524ec362c133b9d431c`。`run_calib.py --design amend7 build` 用 `git show` 把 `deployment/lambda/r2/handler.py`、`deployment/lambda/r2/deliver.c` 與 `deployment/openwhisk/action/{oracle,residency,sqlite_bridge}.py` 寫進 `model/microbench/build/handler-3f7da38/`（git 忽略的目錄），並以 `build.sh` 第 37 行的指令編譯：`gcc -O2 -shared -fPIC -fno-stack-protector -o libr2deliver.so deliver.c`。執行前的檢查：目錄裡剛好是這六個檔，五個原始檔和該 commit 的 blob 逐位元相同，`.so` 和同一指令在暫存目錄重新編譯的結果 sha256 相同，目錄裡沒有 `bundle.json`。commit 與每個檔（含 `.so`）的 sha256 寫進結果目錄的 `env.txt`。
- **載入 handler**：worker 設 `LAMBDA_TASK_ROOT` 為該目錄、移除 `R2_POINT`、不寫 bytecode，然後 `import handler`。handler 在 module 層執行 `ENV = Env()`；因為沒有 `bundle.json`，`Env()` 在第一個 `open` 失敗，只記下錯誤。worker 檢查 `ENV` 的屬性剛好是 `invocations`、`error`、`point`、`init_us`、`init_read_bytes`，`error` 是 `bundle.json` 的 `FileNotFoundError`，`point` 是 None，四個 module 都從該目錄載入；任何一項不符就停止。
- **量名 `cfixed_handler`**：handler 在 request 路徑上送 fg hint 的部分，和 `_measure_plan` 相同（該 commit 的 handler.py 第 429 到 439 行）。計時之前：`fg = handler.Hints(offsets, form, 32)`（handler 在 init 的 `_init_plan` 建立），`pm = residency.PageMap(db_path)`（handler 在 t0 之前建立），`first, last = ctypes.c_uint64(0), ctypes.c_uint64(0)`。計時區段：`t0 = time.monotonic_ns()`，`accepted = fg.deliver(pm.addr, first, last)`，`t1 = time.monotonic_ns()`。樣本的值是 t1 - t0（µs）。另記錄 C 迴圈自己取的 `first`、`last`（相對 t0）、kernel 接受的呼叫數 `accepted` 與 `fg.calls`。
- **形式**（`storage` 欄）：`perpage`（每頁一次 `MADV_WILLNEED`，`r2_deliver_willneed_timed`）與 `chunked`（相鄰頁合併成最多 32 頁一段，每段一次，`r2_deliver_willneed_ranges`；32 是規格 §5 的 W）。
- **頁集合**：N ∈ {1, 4, 16, 64}，和 A 的 `cfixed` 相同：`calib.c` 的 `pick_slots(seed, k = 1, N)`，第 13 頁以後均勻隨機、互不相同、遞增。`handler_calib.py` 的 Python 版本在程式檢查裡和 `calib.c` 的 C 版本逐一比對過（見下）。所以 chunked 的頁和 A 的 coalesce 一樣，大多不相鄰，`fg.calls` 通常等於 N。
- **描述用，不進模型**：每個樣本建 `Hints` 物件的時間（`hints_ns`；handler 在 init 做，不在 T_P(M) 裡）；C 迴圈本身的時間（`last - first`）。
- **配置**：u、b100、b14，參數和 A 相同（`run_calib.py` 的 `DESIGN`）：CPU 10，空轉 10 ms，b100 與 b14 在 `systemd-run --user --scope` 內，CPUQuota 7%，`CPUQuotaPeriodSec` 100ms 與 10ms（實際的 `cpu.max` 是 `7000 100000` 與 `1000 14285`），wait_ms 0、100、100。
- **排程**：10 個 round；每個 round 內三種配置依 seed 決定的順序各跑一個 worker process（共 30 個）；每個 process 跑每個 (形式, N) 各 5 個樣本、順序打亂（40 個）。每格 50 個樣本，24 格，共 1,200 個樣本。設計在 `model/microbench/run_calib.py` 的 `AMEND7`，seed 20261214，config hash `e58ef086`。
- **推估時間**：推估 20 到 30 分鐘（猜測，沒有在 `test.db` 上量過）：修訂 6 用同樣三個配置與真的 drop-caches helper，450 個樣本跑了 8 分 7 秒（`env.txt` 的 `date_utc` 到 `end_utc`，每個樣本約 1.08 s）；scratch 檢查（假 helper）中 Python worker 每個樣本在 u 約 0.014 s、b100 約 0.23 s、b14 約 0.20 s（含 process 啟動）。1,200 個樣本 × 約 1.1 到 1.3 s。

## 每個樣本的步驟（對應 `calib.c`）

1. 由 seed 選頁，建 `Hints`（計 `hints_ns`）。
2. 開 DB：`residency.PageMap(db_path)`（新的 fd 與 `PROT_READ`、`MAP_SHARED` mapping，handler 自己的程式）。handler 在 request 裡、t0 之前才建立它；這裡和 `calib.c` 一樣在 reset 之前建立。兩種順序在 t0 時都是一個沒有碰過的新 mapping：reset 用的是另一個 mapping，mincore 不建立 page table entry。
3. Reset：在另一個 mapping 上 `MADV_COLD`、`MADV_PAGEOUT`、`MADV_DONTNEED`，取消 mapping，執行 drop-caches helper（`test.db` 用 `/usr/local/sbin/drop-caches`）。
4. 用 mincore 數整個檔案的駐留頁（`pre_resident`）。
5. 讀 `cpu.stat`，空轉 10 ms（wall clock），讀頻率；睡 wait_ms；讀頻率、`cpu.stat`、`getrusage`。
6. 計時區段（上面的三行）。
7. 讀頻率、`getrusage`、`cpu.stat`。
8. 每 1 ms 用 mincore 檢查 hint 的頁，直到全部駐留或超過 2 s（`delivered`、`deliver_ms`）；記錄整個檔案的駐留頁數；關閉 `PageMap`。

每列的欄位見 `handler_calib.py` 的 `COLUMNS`（38 欄），和 A 共用的欄位意義相同。

## 有效性（和 A 的 c_fixed 相同，少一條）

- `rc`：`accepted` 等於 `fg.calls`（記錄的 `rc` 是兩者的差）。
- `cold`：reset 後整個檔案沒有駐留頁。
- `cpu_max`：b 配置的 `cpu.max` 等於設定值。
- `freq`：三次頻率讀數都大於 0。
- `delivered`：hint 的每一頁都在 2 秒內駐留（`delivered` = N）。
- A 的 `list_cold`（page list 檔是冷的）不適用：handler 的 page list 是 init 時從 `bundle.json` 讀進記憶體的 offsets，request 路徑上沒有讀檔。A 的 `warmed`（warmer 回報 `warmed_pages` = N）也不適用；對應的檢查是 `rc`。

無效的樣本剔除，依原因計數（`summarize.py`）。

## 判定（校準值怎麼用）

- 每格的值是有效樣本 t1 - t0 的中位數；CI 是以 round 為單位的 cluster bootstrap（10,000 次）；半寬 ≤ 5% 的目標照實報告，沒達到也不追加樣本（和 A 相同，`summarize.py`）。
- **c_fixed_handler**（每個 (形式, 配置)）= 以四個 N 的中位數做最小平方 deliver(N) = c_fixed + slope·N 的截距，和 A 的 c_fixed 算法相同。slope 只是描述；c_dispatch 仍以修訂 6 的 `dispatch_madv` 為準。
- `calibration.tsv` 的主表用量名 `cfixed_handler`，`storage` 欄是形式（`perpage`、`chunked`）。截距放在獨立的一段 `# c_fixed_handler per (warmer mode, config)`，形式名稱改成 `costmodel.ARMS` 用的 warmer 模式（`chunked` 印成 `coalesce`），欄位和 A 的 `# c_fixed per` 段相同（mode、config、c_fixed、slope，後面是描述欄）。用另一個段名是因為 `costmodel.load_calibration` 會同時載入 A 的檔案，而它讀 `# c_fixed per` 段時同一個 key 會靜默覆蓋；分開之後 A 的 warmer c_fixed 仍只給工作站用。
- `model/costmodel.py`（本修訂的結果出來之後再改，改動另外登記在它的 commit）：`load_calibration` 把 `# c_fixed_handler per` 段讀進另一個 dict（key 為 (mode, config)）；`LAMBDA_CALIBRATIONS` 加入本修訂的 `calibration.tsv`；`lambda_parameter` 的 c_fixed 改讀這個 dict，取 u、b100、b14 的最小值與最大值。工作站的 `predict_dT` 仍用 A 的 warmer c_fixed。任何一個配置沒有值時，Lambda 的 c_fixed 視為未校準，不拿 warmer 的值代替。
- 規格 §2 的 D(P) = c_fixed + N·c_dispatch：handler 的計時區段同時包含固定成本與 N 次 `madvise`，所以截距才是 c_fixed，和 A 對 warmer 的處理相同。

## 這次量測不包含的部分（照實列出）

- Lambda 的 CPU、kernel（5.10）與 Python（3.12）都和工作站不同（工作站 kernel 6.17、Python 3.13.7、SQLite 3.46.1）。這是規格 §5 的作法：區間取工作站配置的範圍，不宣稱某一個配置等於 Lambda。
- 計時區段內 Python 的垃圾回收沒有關閉，和 handler 相同。
- handler 的 request 在 t0 之前還做了 `cache_hit_miss`、`_read_bytes` 與 `_meminfo`，`bg_start request` 時 t0 之後還會叫醒 helper thread；這些不在本量測的計時區段裡。本修訂只量 fg 的送出。

## 執行

```
python3 -I model/microbench/run_calib.py --design amend7 build
python3 -I model/microbench/run_calib.py --design amend7 plan
BENCH_LOCK_WAIT=7200 scripts/bench_lock.sh python3 -I model/microbench/run_calib.py --design amend7 run
python3 -I model/microbench/summarize.py results/<dir> > results/<dir>/calibration.tsv
```

`run` 和 A 一樣，在沒有持有 bench lock、CPU mask 不是 8 到 15、工作目錄有未 commit 的改動、DB 的 sha256 不是 `2504a6b1…`、結果目錄已存在時拒絕執行；另外在 handler 目錄不符上面的檢查時拒絕執行。結果寫進 `results/<date>-<sha>-e58ef086/`（`env.txt`、`fingerprint.txt`、`raw.csv`、`plans/`）。

## 已做的程式檢查（不是量測）

2026-12-14，經 bench_lock（`--status` 先確認為 free），程式在 commit 5bd90d8，`scripts/bench_lock.sh python3 -I model/microbench/handler_calib.py check --configs u,b100,b14 --per-cell 2`。這個指令在 `model/microbench/build/` 下（XFS，`/dev/nvme1n1`）建一個 200 MB 隨機 scratch 檔（51,200 頁；與 `test.db` 同一個 inode 或 sha256 開頭為 `2504a6b1` 時拒絕），編譯一個假 helper（只對 scratch 檔 `fsync` 與 `POSIX_FADV_DONTNEED`），結束時刪除整個目錄。不碰 `test.db`，不清整台機器的 cache，不寫 `results/`。

- **staging**：六個檔與固定 commit 的 blob 相同，`.so` 重新編譯後 sha256 相同（`9d56764a…`）。`env.txt` 會記錄的行：`handler_commit`、每個檔的 sha256（`handler.py` `9bdd12be…`、`deliver.c` `34a5d3cd…`、`oracle.py` `892ea877…`、`residency.py` `96e31ebe…`、`sqlite_bridge.py` `2d4c99c4…`、`libr2deliver.so` `9d56764a…`）、編譯指令、gcc 15.2.0、Python 3.13.7、SQLite 3.46.1。
- **載入 handler 沒有副作用**：在 `strace -f -e trace=%file,execve` 下 import，622 個呼叫中沒有任何建立或修改檔案的呼叫（沒有以寫入模式開檔、`mkdir`、`rename`、`unlink` 等）。唯一的寫入模式開檔是 `/dev/null`（O_RDWR），來自 `sqlite_bridge` 的 `ctypes.util.find_library("sqlite3")` 執行 `/sbin/ldconfig -p` 的子程序；這不改任何檔案。`Env()` 對 `bundle.json` 得到 ENOENT，只記下錯誤（`init_read_bytes` 0），handler 目錄裡沒有產生 `__pycache__`。
- **`Hints` 的合併**：pages 13 到 82（連續 70 頁）加第 100 頁，固定 commit 的 `handler.Hints` 給 perpage 71 次、chunked 4 次（32 + 32 + 6 + 1），和檢查自己的計數相同。排程的隨機頁很少相鄰，所以合併在這裡單獨檢查。
- **選頁**：`handler_calib.pick_slots` 和 `calib.c` 的 `pick_slots`（以 `-Dmain=calib_main` 編進一個小程式）在 48 個 plan seed 上、scratch 檔與 `test.db` 兩種頁數下，96 次比對全部相同。
- **樣本**：u、b100、b14 各一個 worker process（b100、b14 在真的 CPUQuota scope 內），每個 (形式, N) 2 個樣本，共 48 個。38 欄全部有值；48 個全部有效（`summarize.invalid_reason` 回傳 None）；`delivered` = N；perpage 的 `calls` = N，chunked 的 `calls` = 檢查自己的計數（隨機頁都不相鄰，所以也是 N）；`accepted` = `calls`；`Hints.pages` = N；C 迴圈的 `first`、`last` 都落在 t0 與 t1 之間。`cpu.max` 在 u 是 `max 100000`，b100 是 `7000 100000`，b14 是 `1000 14285`；b 配置的等待段全部被節流，計時段 0 次。
- **有效性規則會擋下錯的樣本**：把一個樣本的 `rc`、`pre_resident`、`freq_pre_khz`、`delivered` 各改一項，以及把一個 b 配置樣本的 `cpu_max` 改成 `max 100000`，`summarize.invalid_reason` 分別回傳 `rc`、`cold`、`freq`、`delivered`、`cpu_max`。
- **`summarize.py`**：在 scratch 目錄上跑完全程（第一行標 INCOMPLETE，只有 1 個 round，所以沒有 CI），主表 24 格、頻率分布、節流計數與 `# c_fixed_handler per (warmer mode, config)` 段都有輸出，chunked 印成 `coalesce`。scratch 的數字不是量測，不引用。
- **其他設計不受影響**：A、修訂 5、修訂 6 的 config hash 不變（`235199cd`、`ea5c186d`、`219acba9`），新的 `summarize.py` 在三者的結果目錄上的輸出和已 commit 的 `calibration.tsv` 逐位元相同。
- **沒有做的檢查**：`run` 在 `test.db` 上的拒絕路徑（沒有 lock、工作目錄有改動）沒有實際執行，因為 `run` 是量測指令。`run` 的前置檢查除了 handler 目錄的檢查（上面的 staging 檢查用的是同一個函式）之外，和 A 的程式相同；`run` 用的 systemd scope 包裝與 worker 指令也是 scratch 檢查用的同一組函式。

資料沒有保留。
