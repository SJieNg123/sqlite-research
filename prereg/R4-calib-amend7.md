# R4-calib 修訂 7：Lambda R2 handler 送出路徑的 c_fixed，與 init 時建 hint 清單的 c_init

> **登記版本**（2026-12-18，使用者核准）。使用者的決定：Lambda 的 c_fixed 只算 t0 之後的 request 路徑，因為模型要預測 R2 實際量到的東西，而 R2 handler 從 t0 開始計時；c_init 照規格第十四版 §5 只算建 hint 清單的部分。登記前的最後一處改動：c_init 的讀與 parse 移到空轉之前（見下面「c_init 的時序」），理由是 scratch 檢查發現 b14 下 parse 會用掉 quota 而讓 build 被節流。
> 修訂 `prereg/R4-calib.md` 與修訂 1 到 6，原檔不修改。寫於 2026-12-14，branch `r4-costmodel-a7`（自 ffd12bd）；2026-12-18 在 branch `r4-costmodel-a7b`（自 82515a5）加入 c_init（規格第十四版 §5，main 的 ecc0f18）。執行前 commit（含判定與有效性規則），經 bench_lock 執行。

## 為什麼

規格第十二版 §5：Lambda 的 c_fixed 和工作站一樣，要在實際送出 hint 的程式路徑上量。Lambda 上這條路徑是 R2 handler（`deployment/lambda/r2/handler.py` 與 `deliver.c`），不是工作站的 warmer。A 的 c_fixed 量的是 warmer（讀 page list 檔、fork 一個 C 程式），所以 `model/costmodel.py` 目前給 Lambda 的 c_fixed 區間用錯了程式路徑。本修訂在工作站上執行 r2-lambda 固定 commit 的 handler 程式碼，配置 u、b100、b14，Lambda 的區間是三者的最小值與最大值（規格 §5）。

規格第十三版 §5 最後一段：handler 從 t0 開始計時，所以 Lambda 的 c_fixed 只包含 request 路徑上從 t0 到送出呼叫返回的部分；init 時載入 plan 不在 c_fixed 裡。第十四版把 init 的部分再限定：只有和 plan 有關的部分（建 hint 清單：plan 的 offsets、它們的範圍檢查、offset 陣列、`Hints` 物件）是 c_init，冷啟動要付而 baseline 不付，所以另外校準成描述值，和預測並列報告，不進 dT。讀 bundle、算它的 hash、parse 它都不是 c_init：測試用的 bundle 裝了每個 workload 與 seed 的 plan 和 query，baseline 的點也要讀、要 parse，那段時間是 harness 的產物，不是 plan 的成本。為 M 軸切 query 屬於 workload，不屬於 plan。本修訂在同一批 process 裡量 c_init（量名 `cinit_handler`），讀與 parse 另外記錄成描述欄，標明不是 c_init。

## 量什麼

- **程式碼**：r2-lambda 的 commit `3f7da386ee555948a621c524ec362c133b9d431c`。`run_calib.py --design amend7 build` 用 `git show` 把 `deployment/lambda/r2/handler.py`、`deployment/lambda/r2/deliver.c` 與 `deployment/openwhisk/action/{oracle,residency,sqlite_bridge}.py` 寫進 `model/microbench/build/handler-3f7da38/`（git 忽略的目錄），並以 `build.sh` 第 37 行的指令編譯：`gcc -O2 -shared -fPIC -fno-stack-protector -o libr2deliver.so deliver.c`。執行前的檢查：目錄裡剛好是這六個檔，五個原始檔和該 commit 的 blob 逐位元相同，`.so` 和同一指令在暫存目錄重新編譯的結果 sha256 相同，目錄裡沒有 `bundle.json`。commit 與每個檔（含 `.so`）的 sha256 寫進結果目錄的 `env.txt`。
- **Bundle**：`build` 另外用 `git worktree add --detach` 在 `model/microbench/build/worktree-3f7da38/` 建一個固定 commit 的唯讀 worktree（同一批 unified_v7 hotset、workload trace 與 `test.db`，`test.db` 由 LFS 從本機物件取出），在裡面執行該 commit 的 `deployment/lambda/r2/make_bundle.py`（`python3 -I -B`），輸出寫到 `model/microbench/build/bundle-3f7da38/bundle.json`（git 忽略的目錄，不在 handler 目錄裡），然後 `git worktree remove --force`。所以 bundle 的 schema（schema 3：`plans`、`first_query`、`queries`、`labels`、`db`）就是固定 commit 的 handler 所 parse 的。make_bundle 只讀 `test.db`（`mode=ro`），不是量測。輸出是確定的：兩次 build 的 sha256 都是 `cf6457f0169133c380660eaa212b59adf9576694826ac7d65159dd11f61654fd`，1,918,762 bytes，`repository_head` 是固定 commit。這個 sha256 寫在 `AMEND7["bundle_sha256"]`（所以也在 config hash 裡）；執行前的檢查要求檔案存在且 sha256 相同，`env.txt` 記錄 `bundle`（路徑）、`bundle_sha256`、`bundle_size`。
- **載入 handler**：worker 設 `LAMBDA_TASK_ROOT` 為該目錄、移除 `R2_POINT`、不寫 bytecode，然後 `import handler`。handler 在 module 層執行 `ENV = Env()`；因為沒有 `bundle.json`，`Env()` 在第一個 `open` 失敗，只記下錯誤。worker 檢查 `ENV` 的屬性剛好是 `invocations`、`error`、`point`、`init_us`、`init_read_bytes`，`error` 是 `bundle.json` 的 `FileNotFoundError`，`point` 是 None，四個 module 都從該目錄載入；任何一項不符就停止。
- **量名 `cfixed_handler`**：handler 在 request 路徑上送 fg hint 的部分，和 `_measure_plan` 相同（該 commit 的 handler.py 第 429 到 439 行）。計時之前：`fg = handler.Hints(offsets, form, 32)`（handler 在 init 的 `_init_plan` 建立），`pm = residency.PageMap(db_path)`（handler 在 t0 之前建立），`first, last = ctypes.c_uint64(0), ctypes.c_uint64(0)`。計時區段：`t0 = time.monotonic_ns()`，`accepted = fg.deliver(pm.addr, first, last)`，`t1 = time.monotonic_ns()`。樣本的值是 t1 - t0（µs）。另記錄 C 迴圈自己取的 `first`、`last`（相對 t0）、kernel 接受的呼叫數 `accepted` 與 `fg.calls`。
- **形式**（`storage` 欄）：`perpage`（每頁一次 `MADV_WILLNEED`，`r2_deliver_willneed_timed`）與 `chunked`（相鄰頁合併成最多 32 頁一段，每段一次，`r2_deliver_willneed_ranges`；32 是規格 §5 的 W）。
- **頁集合**：N ∈ {1, 4, 16, 64}，和 A 的 `cfixed` 相同：`calib.c` 的 `pick_slots(seed, k = 1, N)`，第 13 頁以後均勻隨機、互不相同、遞增。`handler_calib.py` 的 Python 版本在程式檢查裡和 `calib.c` 的 C 版本逐一比對過（見下）。所以 chunked 的頁和 A 的 coalesce 一樣，大多不相鄰，`fg.calls` 通常等於 N。
- **描述用，不進模型**：每個 `cfixed_handler` 樣本建 `Hints` 物件的時間（`hints_ns`；handler 在 init 做，不在 T_P(M) 裡，計時區段之外）；C 迴圈本身的時間（`last - first`）。
- **量名 `cinit_handler`（描述用，不進 dT）**：handler 在 init 時建 hint 清單的時間，照固定 commit 的 `Env.__init__`（第 294 到 313 行）與 `_init_plan`（第 336 到 338 行）的順序，用 handler 自己的函式。`handler_calib.read_parse` 做第 1、2 步（reset 之後、空轉之前，不是 c_init），`handler_calib.build` 做第 3、4 步（空轉與等待之後計時，就是 c_init）：
  1. `t_a`；開檔並讀 `bundle.json` 的 bytes（`read_ns`，不是 c_init；bundle 在 reset 後是冷的）；
  2. `json.loads`，`handler.parse_point(R2_POINT, bundle)`，取出 point 的 workload、seed 與 plan（`parse_ns`，不是 c_init；取值是三個 dict 查詢）；
  3. **c_init 開始**（空轉與等待之後）：`[o for side in ("fg", "bg") if plan[side] for o in handler.plan_offsets(bundle, w, s, plan[side])]`，範圍檢查 `any(o % 4096 or not 0 <= o < size ...)`（`size` 是 `bundle["db"]["size"]`），`(ctypes.c_uint64 * n)(*offsets)`（`offsets_ns`）；
  4. `_init_plan` 的 `handler.Hints(handler.plan_offsets(bundle, w, s, plan["fg"]), plan["fg_hint"], plan["chunk_pages"])`（`hints_ns`；handler 在這裡再叫一次 `plan_offsets`，這裡照做）；`t_b`。
  
  樣本的值（`t_ns`）是 c_init = `offsets_ns + hints_ns`，即第 3 步開始到 `t_b`。每一步之間取一次 `time.monotonic_ns()`，所以各部分相加剛好等於對應的總和（同一組時鐘讀數相減）；c_init 裡含一次多出的時鐘讀取。不包含（基準也要付，或不是 plan 的成本）：`bundle.json` 與 `MANIFEST.txt` 的 sha256、`first_query` 查詢、`prepare_db`、開 SQLite、pragma 讀回、為 M 切 `queries`、helper thread（沒有 bg）。handler 裡第 3 步與第 4 步之間隔著 MANIFEST hash、`prepare_db` 與開 DB；這裡兩步連續執行，各自的時間分開記錄。
- **c_init 的點**：每個樣本一個合法的 plan point R2_POINT：`dispatch` `plan`，`plan = {fg: <標籤>, fg_hint: <形式>, bg: null, bg_hint: null, bg_start: null, bg_lead_us: 0, chunk_pages: 32}`，`m` 1，`label` 為標籤名，`pragmas` `harness`，`storage` `package`、`tmp_cold` `none`（bundle 在 package 裡；storage 只影響 `prepare_db`，不在 c_init 裡），`point_id` `amend7-cinit-<idx>`。標籤是 bundle 的四個真 plan：Skel、Skel+10、Dump-N、Dump（`AMEND7["cinit_labels"]`），形式 perpage 與 chunked（chunk_pages 32）。workload 與 bundle 的 seed 由樣本的 seed（排程以 design seed 抽出的 63 位元值）決定：workload = (A, B, C)[seed % 3]，bundle seed = `seed // 3 % 10 + 1`；每格 50 個樣本大約平均分到 30 個 (workload, seed)，不是精確輪替。raw.csv 記在 `workload`、`wseed` 欄。plan 的頁數依 workload 差很多（例如 Dump 在 A、B 約 4,400 頁，C 約 470 到 480 頁；Dump-N 28 與 14 頁），所以每格的中位數混了三個 workload。
- **c_init 的欄位**：`storage` 欄是形式，`k` 欄是標籤在 `cinit_labels` 的位置（1 = Skel，2 = Skel+10，3 = Dump-N，4 = Dump），`n` 是 1。`t_ns` = c_init，`read_ns`、`parse_ns`、`offsets_ns`、`hints_ns`，`pages`（`Hints.pages`）、`calls`（`Hints.calls`）、`calls_expected`（`handler_calib.expected_calls` 對同一組 offsets 的獨立計數）、`bundle_resident`、`pre_resident`、`rc`；頻率、`cpu.stat`、`getrusage` 和 cfixed 相同，`timed_*`、`majflt`、`minflt` 只涵蓋 build（c_init）。`page`、`accepted`、`c_first_ns`、`c_last_ns`、`delivered`、`post_file`、`deliver_ms` 留空（不送 hint）；cfixed 列的 c_init 欄位（`workload`、`wseed`、`bundle_resident`、`read_ns`、`parse_ns`、`offsets_ns`）留空。
- **配置**：u、b100、b14，參數和 A 相同（`run_calib.py` 的 `DESIGN`）：CPU 10，空轉 10 ms，b100 與 b14 在 `systemd-run --user --scope` 內，CPUQuota 7%，`CPUQuotaPeriodSec` 100ms 與 10ms（實際的 `cpu.max` 是 `7000 100000` 與 `1000 14285`），wait_ms 0、100、100。
- **排程**：10 個 round；每個 round 內三種配置依 seed 決定的順序各跑一個 worker process（共 30 個）；每個 process 跑每個 (形式, N) 的 `cfixed_handler` 各 5 個樣本（40 個）與每個 (標籤, 形式) 的 `cinit_handler` 各 5 個樣本（40 個），兩種混在一起打亂（80 個）。`cfixed_handler` 每格 50 個樣本，24 格，1,200 個；`cinit_handler` 每格 (標籤, 形式, 配置) 50 個樣本，24 格，1,200 個；共 2,400 個樣本，48 格。設計在 `model/microbench/run_calib.py` 的 `AMEND7`，seed 20261214，config hash `d6786cb9`。加入 c_init 改變了打亂與 seed 的抽取順序，所以 cfixed 樣本的頁集合和 `e58ef086` 那一版不同（該版沒有登記，沒有執行）。
- **推估時間**：推估 45 到 55 分鐘（猜測，沒有在 `test.db` 上量過）：修訂 6 用同樣三個配置與真的 drop-caches helper，450 個樣本跑了 8 分 7 秒（每個樣本約 1.08 s，reset 為主）；2,400 個樣本 × 約 1.1 到 1.3 s。c_init 樣本的讀與 parse 在空轉之前，b14 下會被節流（scratch 檢查：讀約 1 到 14 ms，parse 約 42 到 64 ms），每個樣本多花的時間在 b14 最多。

## 每個樣本的步驟（`cfixed_handler` 對應 `calib.c`）

1. 由 seed 選頁，建 `Hints`（計 `hints_ns`）。
2. 開 DB：`residency.PageMap(db_path)`（新的 fd 與 `PROT_READ`、`MAP_SHARED` mapping，handler 自己的程式）。handler 在 request 裡、t0 之前才建立它；這裡和 `calib.c` 一樣在 reset 之前建立。兩種順序在 t0 時都是一個沒有碰過的新 mapping：reset 用的是另一個 mapping，mincore 不建立 page table entry。
3. Reset：在另一個 mapping 上 `MADV_COLD`、`MADV_PAGEOUT`、`MADV_DONTNEED`，取消 mapping，執行 drop-caches helper（`test.db` 用 `/usr/local/sbin/drop-caches`）。
4. 用 mincore 數整個檔案的駐留頁（`pre_resident`）。
5. 讀 `cpu.stat`，空轉 10 ms（wall clock），讀頻率；睡 wait_ms；讀頻率、`cpu.stat`、`getrusage`。
6. 計時區段（上面的三行）。
7. 讀頻率、`getrusage`、`cpu.stat`。
8. 每 1 ms 用 mincore 檢查 hint 的頁，直到全部駐留或超過 2 s（`delivered`、`deliver_ms`）；記錄整個檔案的駐留頁數；關閉 `PageMap`。

每列的欄位見 `handler_calib.py` 的 `COLUMNS`（44 欄：原本 38 欄加 `workload`、`wseed`、`bundle_resident`、`read_ns`、`parse_ns`、`offsets_ns`），和 A 共用的欄位意義相同。

`cinit_handler` 樣本的步驟：

1. 由 seed 決定 workload 與 bundle seed，寫出 R2_POINT 的 JSON 字串（計時之外；handler 從環境變數讀它）。
2. 開 DB 的 `residency.PageMap`，reset 和上面第 3 步相同。drop-caches helper 讓 `bundle.json` 也變冷（真的 helper 清整台機器的 page cache；scratch 檢查的假 helper 對 scratch 檔與 `bundle.json` 各做 `fsync` 與 `POSIX_FADV_DONTNEED`）。
3. 用 mincore（在新的唯讀 mapping 上，不讀檔）數 `bundle.json` 的駐留頁（`bundle_resident`），然後數 DB 的駐留頁（`pre_resident`）。
4. `read_parse`（上面第 1、2 步，記 `read_ns`、`parse_ns`，不計入 c_init）。
5. 讀 `cpu.stat`，空轉 10 ms，讀頻率；睡 wait_ms；讀頻率、`cpu.stat`、`getrusage`。
6. `build`（上面第 3、4 步）：c_init。
7. 讀頻率、`getrusage`、`cpu.stat`；關閉 `PageMap`。不送 hint，不等駐留。

**c_init 的時序**：handler 在 parse 之後立刻 build。這裡把讀與 parse 放在空轉之前，build 在空轉與等待之後單獨計時，所以 c_init 和其他所有計時區段處在同一種 CPU 狀態（空轉 10 ms，再等 wait_ms）。理由：規格第十四版 §5 說讀與 parse 是 harness 的產物、不是 plan 的成本；如果照 handler 的順序，b14（每 14.3 ms 1 ms）下 parse（約 3.5 ms CPU）會用掉 quota，build 在被節流的狀態下開始，c_init 吸收了 harness 產物造成的節流（第一版 scratch 檢查：8 個 b14 Dump 樣本中 7 個在 14 到 28 ms，u 約 0.5 到 1 ms）。改了時序之後的 scratch 檢查，b14 的 Dump c_init 約 1 ms（見最後一節）。代價：build 不再緊接在 parse 之後，parse 留下的 cache 狀態在空轉期間可能改變。

## 有效性

`cfixed_handler`（和 A 的 c_fixed 相同，少一條）：


- `rc`：`accepted` 等於 `fg.calls`（記錄的 `rc` 是兩者的差）。
- `cold`：reset 後整個檔案沒有駐留頁。
- `cpu_max`：b 配置的 `cpu.max` 等於設定值。
- `freq`：三次頻率讀數都大於 0。
- `delivered`：hint 的每一頁都在 2 秒內駐留（`delivered` = N）。
- A 的 `list_cold`（page list 檔是冷的）不適用：handler 的 page list 是 init 時從 `bundle.json` 讀進記憶體的 offsets，request 路徑上沒有讀檔。A 的 `warmed`（warmer 回報 `warmed_pages` = N）也不適用；對應的檢查是 `rc`。

`cinit_handler` 的有效性：

- `rc`：`read_parse` 與 `build` 都沒有丟出例外（`parse_point` 接受這個點，範圍檢查通過）；有例外時 `rc` 記 1，例外印到 stderr。
- `cold`：`bundle_resident` 是 0，而且 DB 的 `pre_resident` 是 0。
- `cpu_max`、`freq`：和上面相同。
- `delivered` 不適用（不送 hint）。

無效的樣本剔除，依原因計數（`summarize.py`）。

## 判定（校準值怎麼用）

- 每格的值是有效樣本 `t_ns` 的中位數（`cfixed_handler` 是 t1 - t0，`cinit_handler` 是 c_init）；CI 是以 round 為單位的 cluster bootstrap（10,000 次）；半寬 ≤ 5% 的目標照實報告，沒達到也不追加樣本（和 A 相同，`summarize.py`）。
- **c_fixed_handler**（每個 (形式, 配置)）= 以四個 N 的中位數做最小平方 deliver(N) = c_fixed + slope·N 的截距，和 A 的 c_fixed 算法相同。slope 只是描述；c_dispatch 仍以修訂 6 的 `dispatch_madv` 為準。
- `calibration.tsv` 的主表用量名 `cfixed_handler`，`storage` 欄是形式（`perpage`、`chunked`）。截距放在獨立的一段 `# c_fixed_handler per (warmer mode, config)`，形式名稱改成 `costmodel.ARMS` 用的 warmer 模式（`chunked` 印成 `coalesce`），欄位和 A 的 `# c_fixed per` 段相同（mode、config、c_fixed、slope，後面是描述欄）。用另一個段名是因為 `costmodel.load_calibration` 會同時載入 A 的檔案，而它讀 `# c_fixed per` 段時同一個 key 會靜默覆蓋；分開之後 A 的 warmer c_fixed 仍只給工作站用。
- `model/costmodel.py`（本修訂的結果出來之後再改，改動另外登記在它的 commit）：`load_calibration` 把 `# c_fixed_handler per` 段讀進另一個 dict（key 為 (mode, config)）；`LAMBDA_CALIBRATIONS` 加入本修訂的 `calibration.tsv`；`lambda_parameter` 的 c_fixed 改讀這個 dict，取 u、b100、b14 的最小值與最大值。工作站的 `predict_dT` 仍用 A 的 warmer c_fixed。任何一個配置沒有值時，Lambda 的 c_fixed 視為未校準，不拿 warmer 的值代替。
- **c_init**：主表有 `cinit_handler` 的列（`storage` 為形式，`k or N` 為標籤位置，中位數、CI 與其他欄和其他量相同）。另有獨立的一段 `# c_init per (label, form, config)`：每個 (標籤, 形式, 配置) 的有效樣本數、`pages` 與 `calls` 的中位數、c_init 的中位數（µs），build 兩部分各自的中位數（offsets、範圍檢查與陣列；`Hints`），以及標明「not c_init」的讀與 parse 的中位數。各部分的中位數相加不一定等於總和的中位數。c_init 不進 dT，不出現在 c_fixed 的段落，`model/costmodel.py` 不讀它；它和預測並列報告，Lambda 上的值由 R2 handler 在每個點自己記錄（規格 §5）。
- 規格 §2 的 D(P) = c_fixed + N·c_dispatch：handler 的計時區段同時包含固定成本與 N 次 `madvise`，所以截距才是 c_fixed，和 A 對 warmer 的處理相同。

## 這次量測不包含的部分（照實列出）

- Lambda 的 CPU、kernel（5.10）與 Python（3.12）都和工作站不同（工作站 kernel 6.17、Python 3.13.7、SQLite 3.46.1）。這是規格 §5 的作法：區間取工作站配置的範圍，不宣稱某一個配置等於 Lambda。
- 計時區段內 Python 的垃圾回收沒有關閉，和 handler 相同。
- handler 的 request 在 t0 之前還做了 `cache_hit_miss`、`_read_bytes` 與 `_meminfo`，`bg_start request` 時 t0 之後還會叫醒 helper thread；這些不在本量測的計時區段裡。本修訂只量 fg 的送出。
- c_init 的讀與 parse 是 harness 的產物（測試 bundle 裝了每個 workload 與 seed，baseline 的點也讀、也 parse），不是 c_init，只照實記錄。
- c_init 在一個長壽的 worker process 裡重複量：第二個樣本起，Python 的記憶體配置可能重用前一個樣本釋放的空間（前一個 bundle 在該樣本的計時區段之後釋放）。Lambda 在新的 process 裡只做一次。
- 數 `bundle_resident` 要開檔，所以計時區段裡的 `open` 找到的 dentry 與 inode 已在快取裡；只有資料頁是冷的。Lambda 的 bundle 在 squashfs 的 `/var/task`，這裡在 XFS（`/dev/nvme1n1`）。
- Lambda 的 handler 在 parse 之後立刻 build，這裡中間隔著空轉與等待（見「c_init 的時序」）。所以這裡的 c_init 不含 parse 造成的節流；在 Lambda 上，parse 是否讓 build 變慢，由 R2 handler 自己記錄的 read、parse、build 三段時間回答（規格 §5）。c_init 列的 `timed_*`、`majflt`、`minflt` 只涵蓋 build。

## 執行

```
scripts/bench_lock.sh python3 -I model/microbench/run_calib.py --design amend7 build
python3 -I model/microbench/run_calib.py --design amend7 plan
BENCH_LOCK_WAIT=7200 scripts/bench_lock.sh python3 -I model/microbench/run_calib.py --design amend7 run
python3 -I model/microbench/summarize.py results/<dir> > results/<dir>/calibration.tsv
```

`build` 會建立並移除一個 detached worktree，讀 `test.db`（不是量測），建議也經 bench_lock 執行，以免干擾別的量測。`run` 和 A 一樣，在沒有持有 bench lock、CPU mask 不是 8 到 15、工作目錄有未 commit 的改動、DB 的 sha256 不是 `2504a6b1…`、結果目錄已存在時拒絕執行；另外在 handler 目錄不符上面的檢查、或 `bundle.json` 不存在或 sha256 不是 `cf6457f0…` 時拒絕執行。結果寫進 `results/<date>-<sha>-d6786cb9/`（`env.txt`、`fingerprint.txt`、`raw.csv`、`plans/`）。

## 已做的程式檢查（不是量測）

2026-12-18，經 bench_lock（`--status` 先確認為 free），程式在 commit 5fed5d2，`scripts/bench_lock.sh python3 -I model/microbench/handler_calib.py check --configs u,b100,b14 --per-cell 2`（同一指令在 commit 前、程式相同時也跑過一次，結果相同，以下引用 5fed5d2 那一次）。之前先經 bench_lock 執行 `run_calib.py --design amend7 build` 兩次，建出 `bundle.json`（見上）。check 在 `model/microbench/build/` 下（XFS，`/dev/nvme1n1`）建一個 200 MB 隨機 scratch 檔（51,200 頁；與 `test.db` 同一個 inode 或 sha256 開頭為 `2504a6b1` 時拒絕），編譯一個假 helper（對 scratch 檔與 `bundle.json` 各做 `fsync` 與 `POSIX_FADV_DONTNEED`），結束時刪除整個目錄。不在 `test.db` 上量，不清整台機器的 cache，不寫 `results/`。

- **staging 與 bundle**：六個檔與固定 commit 的 blob 相同，`.so` 重新編譯後 sha256 相同（`9d56764a…`）；`bundle.json` 的 sha256 等於 `AMEND7` 釘住的值。`env.txt` 會記錄的行：`handler_commit`、每個檔的 sha256（`handler.py` `9bdd12be…`、`deliver.c` `34a5d3cd…`、`oracle.py` `892ea877…`、`residency.py` `96e31ebe…`、`sqlite_bridge.py` `2d4c99c4…`、`libr2deliver.so` `9d56764a…`）、編譯指令、`bundle`、`bundle_sha256` `cf6457f0…`、`bundle_size` 1918762、gcc 15.2.0、Python 3.13.7、SQLite 3.46.1。build 後 `git worktree list` 裡沒有留下 worktree。
- **載入 handler 沒有副作用**：在 `strace -f -e trace=%file,execve` 下 import，622 個呼叫中沒有任何建立或修改檔案的呼叫。唯一的寫入模式開檔是 `/dev/null`（O_RDWR），來自 `sqlite_bridge` 的 `ctypes.util.find_library("sqlite3")` 執行 `/sbin/ldconfig -p` 的子程序。`Env()` 對 handler 目錄裡的 `bundle.json` 得到 ENOENT，只記下錯誤（`init_read_bytes` 0）。bundle 放在另一個目錄，所以 import 不會載入 plan。
- **`Hints` 的合併**：pages 13 到 82（連續 70 頁）加第 100 頁，固定 commit 的 `handler.Hints` 給 perpage 71 次、chunked 4 次（32 + 32 + 6 + 1），和檢查自己的計數相同。
- **選頁**：`handler_calib.pick_slots` 和 `calib.c` 的 `pick_slots` 在 48 個 cfixed plan seed 上、scratch 檔與 `test.db` 兩種頁數下，96 次比對全部相同。
- **樣本**：u、b100、b14 各一個 worker process（b100、b14 在真的 CPUQuota scope 內），每個 (形式, N) 的 cfixed 與每個 (標籤, 形式) 的 c_init 各 2 個樣本，共 96 個（各 48）。每列有值的欄位剛好是該量適用的欄位（cfixed 列的 6 個 c_init 欄位留空；c_init 列的 7 個送出欄位留空）；96 個全部有效。cfixed：`delivered` = N，`calls`、`accepted`、`Hints.pages` 和以前一樣全對，C 迴圈的時鐘在 t0 與 t1 之間。c_init：48 列的 `bundle_resident` 與 `pre_resident` 都是 0；`offsets_ns + hints_ns` 等於 `t_ns`（每列逐一相等）；`pages` 等於檢查自己從 `bundle.json` 讀到的該 (workload, seed, 標籤) 的 offsets 數，`calls` 等於檢查自己由這些 offsets 算出的呼叫數，perpage 的 `calls` 等於頁數。Dump 兩種形式都有：例如 A/3 的 Dump 4,420 頁 chunked 139 次，B/4 的 Dump 4,431 頁 perpage 4,431 次，C/2 的 Dump 467 頁 chunked 15 次、perpage 467 次，都和獨立計數相同。b100 的 c_init 樣本計時段 0 次節流；b14 的 c_init 樣本有一半在 `load_plan` 期間被節流（parse 用掉 quota）。兩次 scratch 檢查共 8 個 b14 Dump 樣本中，7 個的 c_init 在 14 到 28 ms，1 個 0.8 ms；u 的 Dump 是 0.5 到 1.0 ms。這是第一版時序（build 緊接在 parse 之後）的結果，也是「c_init 的時序」那一段改動的原因，不是量測結果。
- **有效性規則會擋下錯的樣本**：cfixed 列改 `rc`、`pre_resident`、`freq_pre_khz`、`delivered`，c_init 列改 `rc`、`pre_resident`、`bundle_resident`、`freq_post_khz`，以及兩種量各一個 b 配置樣本把 `cpu_max` 改成 `max 100000`，`summarize.invalid_reason` 分別回傳 `rc`、`cold`、`freq`、`delivered`、`rc`、`cold`、`cold`、`freq`、`cpu_max`、`cpu_max`。c_init 列的 `delivered` 是空字串而 `invalid_reason` 照樣回傳有效，表示它不看 `delivered`。
- **`summarize.py`**：在 scratch 目錄上跑完全程（第一行標 INCOMPLETE，只有 1 個 round，所以沒有 CI），主表有 24 個 `cfixed_handler` 格與 24 個 `cinit_handler` 格，`# c_fixed_handler per (warmer mode, config)` 段只有 cfixed，`# c_init per (label, form, config)` 段有 24 列，讀與 parse 標成 not c_init。scratch 的數字不是量測，不引用。
- **其他設計不受影響**：A、修訂 5、修訂 6 的 config hash（`235199cd`、`ea5c186d`、`219acba9`）與 `schedule()` 的輸出和修改前相同；新的 `summarize.py` 在三者的結果目錄（`results/2026-12-11-46e7a4a-235199cd`、`results/2026-12-12-4751e2d-ea5c186d`、`results/2026-12-13-053827e-219acba9`）上的輸出和已 commit 的 `calibration.tsv` 逐位元相同。
- **沒有做的檢查**：`run` 在 `test.db` 上的拒絕路徑沒有實際執行，因為 `run` 是量測指令；用真的 drop-caches helper 時 `bundle_resident` 是否為 0 只在正式執行時才看得到（有效性規則會把不是 0 的樣本剔除）。

資料沒有保留。

2026-12-18，登記前改了 c_init 的時序（讀與 parse 移到空轉之前，見「c_init 的時序」），之後再經 bench_lock 跑同一個 check（`--configs u,b100,b14 --per-cell 2`），結果：`handler_calib check: passed`，96 個樣本全部有效；c_init 的 Dump（中位數，每格 2 個 scratch 樣本，不是量測）：perpage u 531、b100 404、b14 968 µs，chunked u 554、b100 918、b14 990 µs；b14 不再出現 14 到 28 ms 的值。讀與 parse 在 b14 下仍被節流（parse 約 42 到 64 ms），它們不是 c_init。
