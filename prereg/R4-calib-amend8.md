# R4-calib 修訂 8：c_init 在 handler 39fcefa 上重量（規格第十六版 §5）

> **登記版本**（2026-12-19，使用者核准：handler 固定在 r2-lambda 39fcefa，只重量 c_init，量法、配置與計時順序和修訂 7 相同，c_fixed 不重量；結果換進 `lambda_c_init`）。寫於 2026-12-18，branch `r4-costmodel-a8`（自 91cda5e）。
> 修訂 `prereg/R4-calib.md` 與修訂 1 到 7，原檔不修改。執行前 commit（含判定與有效性規則），經 bench_lock 執行。

## 為什麼

規格第十六版 §5 把 c_init 限定為 plan 實際需要的工作：plan 的 offsets 算一次、它們的範圍檢查（包含每個 offset 都是整數的檢查）、hint 物件。legacy 路徑才用的 offset 陣列，和同一組 offsets 的第二次計算，都不算。修訂 7 的 c_init 照 r2-lambda `3f7da38` 的 handler 量，那一版在 init 裡建 offset 陣列，並且為 fg 再叫一次 `plan_offsets`；兩者都不在第十六版的定義裡。

#3 照第十六版改了 handler，定版在 r2-lambda 的 `39fcefa9c274c232bb4c3cd256fbe7fef646fac1`（`8ea261b`：每組 offsets 只算一次，plan point 不建 offset 陣列；`39fcefa`：加回整數檢查 `operator.index`，取代原本靠建 offset 陣列時 ctypes 擋下的壞資料）。這一版的 handler 自己在 init 裡計時三段：`bundle_read_us`、`bundle_parse_us`、`hint_build_us`；`hint_build_us` 就是 c_init（handler.py 第 323 到 340 行，`lap = time.monotonic_ns()` 到 `self.hint_build_us, _ = _lap(lap)`，整數檢查在第 335 到 337 行，在這段之內）。

本修訂只重量 c_init，handler 固定在 `39fcefa`；方法、配置與時序和修訂 7 的 c_init 相同。c_fixed 不重量：`3f7da38` 與 `39fcefa` 之間 handler 的改動只在說明文字、`_lap`、`Env.__init__`、`_init_plan` 與回傳紀錄的欄位；`Hints`、`_measure_plan`、`plan_offsets`、`parse_point`、`parse_plan` 的原始碼兩版逐字相同（以 `ast.get_source_segment` 比對 sha256），`deliver.c` 相同（同一個 blob，`.so` 的 sha256 都是 `9d56764a…`）。所以修訂 7 的 `cfixed_handler` 量的 request 路徑在 `39fcefa` 上沒有變。

## 量什麼

- **程式碼**：r2-lambda 的 commit `39fcefa9c274c232bb4c3cd256fbe7fef646fac1`。`run_calib.py --design amend8 build` 用 `git show` 把 `deployment/lambda/r2/handler.py`、`deployment/lambda/r2/deliver.c` 與 `deployment/openwhisk/action/{oracle,residency,sqlite_bridge}.py` 寫進 `model/microbench/build/handler-39fcefa/`（git 忽略的目錄），以 `build.sh` 第 37 行的指令編譯 `libr2deliver.so`。執行前的檢查和修訂 7 相同：目錄裡剛好是這六個檔，五個原始檔和該 commit 的 blob 逐位元相同，`.so` 和同一指令在暫存目錄重新編譯的結果 sha256 相同，目錄裡沒有 `bundle.json`。另加一條：`handler.py` 第 323 到 340 行（含換行）的 sha256 必須是 `96b0b276794ab2581fb033d3a778c3d134134d2c672c02aeb0f932da8daca123`（`AMEND8["hint_build_lap"]`，在 config hash 裡）。這條在 `run` 的事前檢查與每個 worker 載入 handler 之前都做，不符就停止，所以 driver 模仿的程式碼不會和 handler 分開漂移。commit、每個檔（含 `.so`）與這段的 sha256 寫進結果目錄的 `env.txt`。
- **Bundle**：和修訂 7 相同的作法，用 `39fcefa` 的 detached worktree（用完移除）跑該 commit 的 `make_bundle.py`，輸出到 `model/microbench/build/bundle-39fcefa/bundle.json`。`make_bundle.py` 在兩個 commit 之間沒有改動；輸出和修訂 7 的 bundle 只差 `repository_head` 一個欄位（parse 後逐欄比對）。兩次 build 的 sha256 都是 `d1d79cb79dd332f00b9f9fe2712c3f72f278a39fade90d702a0d0b05101772cc`，1,918,762 bytes。這個值寫在 `AMEND8["bundle_sha256"]`；執行前的檢查要求檔案存在且 sha256 相同。
- **載入 handler**：和修訂 7 相同（`LAMBDA_TASK_ROOT` 設為該目錄，沒有 `bundle.json`，`Env()` 在第一個 `open` 失敗只記下錯誤）。`39fcefa` 的 `Env()` 在開檔之前先把三段計時設為 None，所以 worker 檢查 `ENV` 的屬性剛好是 `invocations`、`error`、`point`、`init_us`、`init_read_bytes` 加上 `bundle_read_us`、`bundle_parse_us`、`hint_build_us`，後三者都是 None。另外檢查 handler 的 `collections` 與 `operator` 就是 driver 用的同一個 module 物件。
- **量名 `cinit_handler`（描述用，不進 dT）**：c_init 是 `39fcefa` 的 `hint_build_us` 那一段，`handler_calib.build_39fcefa` 照第 323 到 340 行的順序逐句執行，用 handler 自己的 `plan_offsets` 與 `Hints`：
  1. `lap = time.monotonic_ns()`（c_init 開始）；`plan = point.get("plan")`；`sets = {side: plan_offsets(bundle, w, s, plan[side]) for side in ("fg", "bg") if plan[side]}`（`offsets_ns`）；
  2. `size = bundle["db"]["size"]`；範圍檢查 `any(o % 4096 or not 0 <= o < size for offsets in sets.values() for o in offsets)`，不通過就丟出 `ValueError`（`bounds_ns`）；
  3. 整數檢查：對每組 offsets `collections.deque(map(operator.index, offsets), maxlen=0)`（`intcheck_ns`）；
  4. `hint = lambda side: Hints(sets[side], plan[side + "_hint"], plan["chunk_pages"]) if side in sets else None`；`fg_hints, bg_hints = hint("fg"), hint("bg")`（`hints_ns`）；c_init 結束。

  和 handler 的差別（照實列出）：省略兩個 `if plan is None` 分支（legacy point 才走，這裡的點都是 plan point，handler 在這裡只多做兩次 `is None` 比較）；`self.` 的屬性換成區域變數；`plan_offsets` 與 `Hints` 經 handler module 的屬性取用（handler 自己是 module 全域名稱查詢）；各部分之間多三次 `time.monotonic_ns()`。`w`、`s` 和 handler 一樣在這段之前取出（第 321 行）。樣本的值（`t_ns`）是 c_init，四個部分是同一組時鐘讀數相鄰相減，所以相加剛好等於 `t_ns`；c_init 裡含三次多出的時鐘讀取。沒有 offset 陣列，沒有第二次 `plan_offsets`。
- **讀與 parse（不是 c_init）**：和修訂 7 的 `read_parse` 相同，在 reset 之後、空轉之前：讀 `bundle.json` 的 bytes（`read_ns`），`json.loads` 與 `parse_point`（`parse_ns`）。handler 的 `bundle_read_us` 另外含 sha256，這裡和修訂 7 一樣不算 hash（不是 c_init，只是描述欄）。
- **c_init 的點、標籤、形式、workload 與 seed**：和修訂 7 相同：`dispatch` `plan`，`plan = {fg: <標籤>, fg_hint: <形式>, bg: null, bg_hint: null, bg_start: null, bg_lead_us: 0, chunk_pages: 32}`，`m` 1，`pragmas` `harness`，`storage` `package`，`tmp_cold` `none`，`point_id` `amend8-cinit-<idx>`。標籤 Skel、Skel+10、Dump-N、Dump，形式 perpage 與 chunked（chunk_pages 32）。workload = (A, B, C)[seed % 3]，bundle seed = `seed // 3 % 10 + 1`，seed 是排程以 design seed 抽出的 63 位元值。沒有 bg，所以 `bg_hints` 是 None。
- **欄位**：修訂 7 的 44 欄加 `bounds_ns`、`intcheck_ns`（46 欄）。`offsets_ns` 在本修訂只是 `plan_offsets`（修訂 7 的 `offsets_ns` 含範圍檢查與陣列，兩者不可直接比較）。`pages`、`calls` 是 `fg_hints.pages`、`fg_hints.calls`；`calls_expected` 是 `handler_calib.expected_calls` 對同一組 offsets 的獨立計數。cfixed 專用的欄位（`page`、`accepted`、`c_first_ns`、`c_last_ns`、`delivered`、`post_file`、`deliver_ms`）留空。
- **配置**：u、b100、b14，參數和 A 相同（CPU 10，空轉 10 ms，b100 與 b14 在 `systemd-run --user --scope` 內，CPUQuota 7%，period 100ms 與 10ms，wait_ms 0、100、100）。
- **排程**：10 個 round；每個 round 內三種配置依 seed 決定的順序各跑一個 worker process（共 30 個）；每個 process 跑每個 (標籤, 形式) 各 5 個樣本（40 個），打亂。每格 (標籤, 形式, 配置) 50 個樣本，24 格，共 1,200 個。沒有 cfixed 樣本。設計在 `model/microbench/run_calib.py` 的 `AMEND8`，seed 20261219，config hash `23daead3`。
- **推估時間**：猜測 22 到 30 分鐘，沒有在 `test.db` 上量過。依據：修訂 7 用同樣三個配置與真的 drop-caches helper，2,400 個樣本跑了 51 分 18 秒（`env.txt` 的 `date_utc` 到 `end_utc`），平均每個樣本約 1.28 s，reset 為主；本修訂 1,200 個樣本。`run_calib.py plan` 印的「5 to 12 min」是所有設計共用的舊猜測，不適用。

## 每個樣本的步驟

和修訂 7 的 `cinit_handler` 相同：

1. 由 seed 決定 workload 與 bundle seed，寫出 R2_POINT 的 JSON 字串（計時之外）。
2. 開 DB 的 `residency.PageMap`，reset（另一個 mapping 上 `MADV_COLD`、`MADV_PAGEOUT`、`MADV_DONTNEED`，取消 mapping，執行 drop-caches helper；真的 helper 清整台機器的 page cache，所以 `bundle.json` 也變冷）。
3. 用 mincore 數 `bundle.json` 的駐留頁（`bundle_resident`），再數 DB 的駐留頁（`pre_resident`）。
4. 讀與 parse（`read_ns`、`parse_ns`，不是 c_init）。
5. 讀 `cpu.stat`，空轉 10 ms，讀頻率；睡 wait_ms；讀頻率、`cpu.stat`、`getrusage`。
6. c_init（上面的第 1 到 4 部分）。
7. 讀頻率、`getrusage`、`cpu.stat`；關閉 `PageMap`。不送 hint。

時序的理由和代價見修訂 7 的「c_init 的時序」：handler 在 parse 之後立刻 build，這裡 build 在空轉與等待之後單獨計時。

## 有效性

和修訂 7 的 `cinit_handler` 相同：

- `rc`：讀、parse 與 c_init 都沒有丟出例外（`parse_point` 接受這個點，範圍檢查與整數檢查都通過）；有例外時 `rc` 記 1，例外與丟出它的那一行印到 stderr。
- `cold`：`bundle_resident` 是 0，而且 DB 的 `pre_resident` 是 0。
- `cpu_max`：b 配置的 `cpu.max` 等於設定值。
- `freq`：三次頻率讀數都大於 0。

無效的樣本剔除，依原因計數（`summarize.py`）。

## 判定（校準值怎麼用）

- 每格的值是有效樣本 `t_ns`（c_init）的中位數；CI 是以 round 為單位的 cluster bootstrap（10,000 次）；半寬 ≤ 5% 的目標照實報告，沒達到也不追加樣本。
- `calibration.tsv` 的主表有 `cinit_handler` 的列（`storage` 為形式，`k or N` 為標籤在 `cinit_labels` 的位置）。另有獨立的一段 `# c_init per (label, form, config)`：有效樣本數、`pages` 與 `calls` 的中位數、c_init 的中位數，四個部分（offsets、範圍檢查、整數檢查、`Hints`）各自的中位數，以及標明「not c_init」的讀與 parse 的中位數。各部分的中位數相加不一定等於總和的中位數。沒有 c_fixed 的段落。
- c_init 不進 dT，`model/costmodel.py` 不讀它；它和預測並列報告。本修訂的 c_init 取代修訂 7 的 c_init 作為工作站上的描述值；修訂 7 的 c_init 照實保留，標明是 `3f7da38` 的 build（含 offset 陣列與第二次 `plan_offsets`），不是規格第十六版定義的量。修訂 7 的 c_fixed_handler 不受影響。
- Lambda 上的 c_init 由 R2 handler 在每個點自己記錄的 `hint_build_us` 給出（規格 §5），和這裡量的是同一段程式碼。

## 這次量測不包含的部分（照實列出）

和修訂 7 相同的限制：Lambda 的 CPU、kernel（5.10）與 Python（3.12）都和工作站不同（工作站 kernel 6.17、Python 3.13.7）；計時區段內沒有關閉垃圾回收；c_init 在長壽的 worker process 裡重複量；`bundle_resident` 要開檔，所以 dentry 與 inode 已在快取裡；這裡的 c_init 不含 parse 造成的節流。另外：

- driver 模仿 handler 的那一段，不是直接執行 handler 的 `Env.__init__`（`Env()` 還會讀 MANIFEST、開 DB、建 helper）。對應關係由逐句照抄與 sha256 釘住的原始碼保證，差別列在上面。
- 三次多出的時鐘讀取在 c_init 之內（每次約數十 ns，Skel 的 c_init 在 scratch 檢查中約 17 到 50 µs）。

## 執行

```
scripts/bench_lock.sh python3 -I model/microbench/run_calib.py --design amend8 build
python3 -I model/microbench/run_calib.py --design amend8 plan
BENCH_LOCK_WAIT=7200 scripts/bench_lock.sh python3 -I model/microbench/run_calib.py --design amend8 run
python3 -I model/microbench/summarize.py results/<dir> > results/<dir>/calibration.tsv
```

`run` 的拒絕條件和修訂 7 相同（沒有持有 bench lock、CPU mask 不是 8 到 15、工作目錄有未 commit 的改動、DB 的 sha256 不是 `2504a6b1…`、結果目錄已存在、handler 目錄不符、`bundle.json` 不存在或 sha256 不是 `d1d79cb7…`），另加 `handler.py` 第 323 到 340 行的 sha256 不是 `96b0b276…`。結果寫進 `results/<date>-<sha>-23daead3/`。`build` 在每個要執行的 checkout 裡各做一次（`build/` 是 git 忽略的目錄）；它建立並移除一個 detached worktree，讀 `test.db`（不是量測），建議經 bench_lock 執行。

## 已做的程式檢查（不是量測）

2026-12-18，經 bench_lock（`--status` 先確認為 free），程式在 commit 4c5567c，`scripts/bench_lock.sh python3 -I model/microbench/handler_calib.py check --design amend8 --configs u,b100,b14 --per-cell 2`（commit 前、程式只差一處不影響 amend8 的修正時也跑過一次，結果相同）。之前先經 bench_lock 執行 `run_calib.py --design amend8 build` 兩次。check 在 `model/microbench/build/` 下（XFS，`/dev/nvme1n1`）建一個 200 MB 隨機 scratch 檔（51,200 頁；與 `test.db` 同一個 inode 或 sha256 開頭為 `2504a6b1` 時拒絕），用和修訂 7 相同的假 helper（對 scratch 檔與 `bundle.json` 各做 `fsync` 與 `POSIX_FADV_DONTNEED`），結束時刪除整個目錄。不在 `test.db` 上量，不清整台機器的 cache，不寫 `results/`。

- **staging 與 bundle**：六個檔與 `39fcefa` 的 blob 相同，`.so` 重新編譯後 sha256 相同；`handler.py` 第 323 到 340 行的 sha256 等於釘住的值；`bundle.json` 的 sha256 等於 `AMEND8` 釘住的值。`env.txt` 會記錄的行：`handler_commit`、每個檔的 sha256（`handler.py` `536935a3…`、`deliver.c` `34a5d3cd…`、`oracle.py` `892ea877…`、`residency.py` `96e31ebe…`、`sqlite_bridge.py` `2d4c99c4…`、`libr2deliver.so` `9d56764a…`）、編譯指令、`bundle`、`bundle_sha256` `d1d79cb7…`、`bundle_size` 1918762、`hint_build_lap`（行號與 sha256）、gcc 15.2.0、Python 3.13.7。build 後 `git worktree list` 裡沒有留下 worktree。
- **載入 handler 沒有副作用**：在 `strace -f -e trace=%file,execve` 下 import，643 個呼叫中沒有任何建立或修改檔案的呼叫（唯一的寫入模式開檔是 `/dev/null`，來自 `ldconfig -p` 的子程序，和修訂 7 相同）。`Env()` 對 `bundle.json` 得到 ENOENT，三段計時都是 None，`init_read_bytes` 0。
- **`Hints` 的合併**：pages 13 到 82 加第 100 頁，`39fcefa` 的 `handler.Hints` 給 perpage 71 次、chunked 4 次，和檢查自己的計數相同。
- **樣本**：u、b100、b14 各一個 worker process（b100、b14 在真的 CPUQuota scope 內），每個 (標籤, 形式) 2 個樣本，共 48 個，全部有效，沒有任何問題。每列有值的欄位剛好是 c_init 適用的欄位。48 列的 `bundle_resident` 與 `pre_resident` 都是 0；`offsets_ns + bounds_ns + intcheck_ns + hints_ns` 等於 `t_ns`（每列逐一相等）；`pages` 等於檢查自己從 `bundle.json` 讀到的該 (workload, seed, 標籤) 的 offsets 數，`calls` 等於檢查自己由這些 offsets 算出的呼叫數，perpage 的 `calls` 等於頁數。Dump 兩種形式都有：例如 B/2 的 Dump 4,397 頁 chunked 139 次，B/4 的 Dump 4,431 頁 perpage 4,431 次，C/1 的 Dump 483 頁 chunked 16 次，C/8 的 Dump 482 頁 perpage 482 次，都和獨立計數相同。
- **整數檢查在 c_init 之內**：把 bundle 複本裡每個 (workload, seed) 的四個標籤各一個 offset 換成同一頁的浮點數（例如 8192 換成 8192.0，範圍檢查照樣通過），在 u 用同一個 worker 跑每個 (標籤, 形式) 各 1 個樣本（8 個）。8 個樣本的 `rc` 都是 1，`t_ns` 都是空的，`read_ns`、`parse_ns` 都有值（parse 成功，失敗發生在 c_init），`bundle_resident` 都是 0；stderr 的例外都是 `TypeError: 'float' object cannot be interpreted as an integer`，丟出的那一行都是 `build_39fcefa` 的 `collections.deque(map(operator.index, offsets), maxlen=0)`，在 c_init 的計時區段之內。chunked 也一樣被擋下（`Hints` 的 chunked 合併本身不會發現浮點數，這是 `39fcefa` 加這條檢查的理由）。
- **原始碼釘住的檢查會拒絕改過的 handler**：把 staging 目錄複製一份，`handler.py` 分別改成 (a) 整數檢查那一行換成 `pass`、(b) 檔案最前面插入一行（第 323 到 340 行整段下移）；worker 的 import 兩次都以 exit 1 拒絕，訊息是第 323 到 340 行的 sha256 不是 driver 模仿的那一段。
- **有效性規則會擋下錯的樣本**：c_init 列改 `rc`、`pre_resident`、`bundle_resident`、`freq_post_khz`，以及一個 b 配置樣本把 `cpu_max` 改成 `max 100000`，`summarize.invalid_reason` 分別回傳 `rc`、`cold`、`cold`、`freq`、`cpu_max`。
- **`summarize.py`**：在 scratch 目錄上跑完全程（第一行標 INCOMPLETE，只有 1 個 round，所以沒有 CI），主表有 24 個 `cinit_handler` 格，沒有 c_fixed 段，`# c_init per (label, form, config)` 段有 24 列，四個部分各一欄，讀與 parse 標成 not c_init。scratch 的數字不是量測，不引用。
- **其他設計不受影響**：A、修訂 5、6、7 的 config hash（`235199cd`、`ea5c186d`、`219acba9`、`d6786cb9`）與 `schedule()` 的輸出和修改前相同；新的 `summarize.py` 在五個已有 `calibration.tsv` 的結果目錄（`results/2026-12-11-46e7a4a-235199cd`、`results/2026-12-12-4751e2d-ea5c186d`、`results/2026-12-13-053827e-219acba9`、`results/2026-12-18-0a4d402-d6786cb9`、`results/2026-12-18-7b0d126-d6786cb9`）上的輸出和已 commit 的檔逐位元相同。在這個 worktree 用新程式重新 `--design amend7 build`，六個檔與 `bundle.json` 的 sha256 和修訂 7 執行用的 staging 相同（`cf6457f0…`、`9d56764a…`），再經 bench_lock 跑修訂 7 的 check（`--configs u,b100,b14 --per-cell 2`）：96 個樣本全部有效，pick_slots 96 次比對全部相同，`handler_calib check: passed`。
- **沒有做的檢查**：`run` 在 `test.db` 上的拒絕路徑沒有實際執行，因為 `run` 是量測指令；用真的 drop-caches helper 時 `bundle_resident` 是否為 0 只在正式執行時才看得到（有效性規則會把不是 0 的樣本剔除）。

資料沒有保留。
