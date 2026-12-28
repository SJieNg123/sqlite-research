# 工作站執行計畫：在 SJ 預約的時段依序跑

工作站上所有計時的 run，都只在 SJ 預約的時段裡跑（PI 決定，2026-12-23）。不輪詢，也不在條件符合時自動開始。順序固定如下：

1. LG1 校準第一段
2. LG1 校準第二段（含 C7）
3. final batch
4. R5：護欄第 4 條的同日比對，加上 R5 batch。R5 登記後再加進本計畫。

前一段沒有完成並通過它的檢查，後一段就不開始。

**LG1-amend3（2026-12-29）之後的順序。** 校準第一段、C2、C7 不跑，也不算門檻，下面第 1、2 節只留作紀錄。現在的順序是：

1. C3（護欄第 4 條），見〈2b. C3〉。
2. C3 通過就接著開始 final batch，不用再等 PI。沒通過，或 C3 沒跑完，就停下來，結果交給 PI。
3. R5。

guard 維持 record 模式，`config/load_guard.json` 不改。下面〈每一段開始前都要檢查〉的第 5 項（安靜條件）不再是開始的條件。monitor 在背景以 record 模式執行，它的檢查窗只用於 LG1-amend3 d 的敏感度版本。

## 每一段的內容與預估時間

這些時間是估計，不是量測，算法和 LG1〈Calibration runs〉相同：每個 runner 的執行次數，乘以過去每次的時間再加上 guard 的 0.3 s。

| # | 段 | 內容 | 執行次數 | 預估時間 | 出處 |
|---|---|---|---|---|---|
| 1 | 校準第一段 | C1（run_r3，2 rep）、C4（run_experiment）、C5（aging）、C6（YCSB YC） | 22,568 | 約 7.8 h | LG1 的 C1 5.4 h、C4 1.5 h、C5 0.2 h、C6 0.7 h；次數來自 `tools/lg1_period1.py plan` |
| 2 | 校準第二段 | C2（smoke）、C3（護欄第 4 條，新舊 runner 交錯）；接著合併兩段的資料、計算門檻、驗證；最後是 C7（正向對照 P1–P4） | 1,188 + 11,520，加上 C7 | 約 5.8 h，另加計算門檻的時間 | LG1 的 C2 0.6 h、C7 0.3 h；C3 是 LG1 的 4.1 h 乘上 11,520 / 9,600。LG1 的 9,600 沒有算 warmup，每格是 5 個 rep 加 1 個 warmup（`tools/lg1_period2.py` 的 C3_REPS） |
| 3 | final batch | 10 個 block，每個 block 是一個 seed | 96,710 | 約 31.3 h，每個 block 約 3.1 h | `python3 tools/final_batch_plan.py summary` |
| 4 | R5 | 等 R5 登記後補上 | | | |

預約時段時，建議時段長度比預估時間多留兩成。這是推測：LG1 的估計沒有計入安靜條件不符時的等待，也沒有計入 guard 的重試。

## 每一段開始前都要檢查

以下每一項都要在 SJ 的時段開始時，由執行的人實際跑過並記錄下來。任何一項不符，這一段就不開始，並回報 PI。

1. **沒有其他 benchmark。** `scripts/bench_lock.sh --status` 的第一行是 `free`。
2. **sjie 沒有其他工作。** 沒有其他 Claude session、subagent、測試或 build。
3. **自動更新。** 下面兩種情況都放行，但兩種都要把指令的輸出記進這一段的紀錄（PI 決定，2026-12-23）。兩種都不符時，這一段不開始。

   **(a) 管理員已經關掉自動更新。** 三個 unit 都是 `disabled` 或 `masked`：

   ```bash
   systemctl is-enabled unattended-upgrades apt-daily-upgrade.timer apt-daily.timer
   systemctl list-timers --all apt-daily-upgrade.timer apt-daily.timer
   ```

   **(b) 沒有關掉，但現在沒有東西可升級。** 要記兩件事：

   - apt 的更新來源最後一次更新的日期，分成兩個：本機最後一次抓取來源的時間（`pkgcache.bin` 的時間），以及每個來源 InRelease 的發布日期。
   - python3、bash、dash 都沒有可升級的版本，也就是 `apt-cache policy` 的 Installed 等於 Candidate。python3 只是 meta 套件，實際的直譯器在 python3.13 和 python3.13-minimal，2026-04-01 被自動升級的也是 python3.13-minimal，所以這兩個一起查。五個套件的 Installed 都必須等於 Candidate。

   ```bash
   ls -l --time-style=+%FT%T /var/cache/apt/pkgcache.bin
   for f in /var/lib/apt/lists/*InRelease; do printf '%s  %s\n' "$(grep -m1 '^Date:' "$f" | cut -d' ' -f2-)" "$(basename "$f")"; done
   apt-cache policy python3 python3.13 python3.13-minimal bash dash | grep -E '^[a-z]|Installed|Candidate'
   ```

   2026-12-23 查過，符合 (b)：
   - 三個 unit 都還是 `enabled`。
   - 本機最後一次抓取是 2026-12-22T02:26。
   - questing-security 的 InRelease 日期是 2026-07-20，questing-updates 是 2026-07-17。
   - 五個套件的 Installed 都等於 Candidate。

   (b) 只保證開始那一刻沒有可升級的版本。如果這一段進行中，apt 抓到了新版本並升級了直譯器，final batch 的入口腳本會把正在跑的 block 作廢，之後照樣續跑，並記下這次變化（PI 決定，2026-12-22）。校準的那兩段不檢查直譯器，所以 (b) 之下，要在這一段結束時再查一次 `apt-cache policy` 和 `/var/log/apt/history.log`，並記錄下來。
4. **build 沒有變。**
   - final-batch worktree 停在這一段要用的 commit，而且 `git status --short` 沒有輸出。第一、二段用的是 1f1b4ce：d915a7f 加上 cpu_guard 改成 LG1 形狀 (i) 的兩個 commit，harness 和 d915a7f 逐位元組相同。final batch 用的 commit 見下面的〈final batch〉。
   - `sha256sum pipeline/engine/benchmark_harness/benchmark_harness` 是 `77e4e937…`。
   - 三個資料庫通過 `notes/final-batch-runbook.md` 第 4 步的檢查，每一行都是 `OK`。
5. **安靜條件，版本 b。** MemAvailable ≥ 16 GiB；memory 和 io 的 PSI avg10 都是 0；其他使用者在 16 顆量測 CPU 上的 10 秒用量低於一顆 CPU 的 5%。

   校準的啟動腳本和 final batch 的入口腳本開始前都會自己再查一次。手動先查一次，可以免得拿 lock 之後才發現不符：

   ```bash
   cd /home/sjie/restored-u03/sqlite-final-batch
   taskset -c 0-7,16-23 python3 -c "import sys, json; sys.path[:0]=['scripts','tools']; import final_batch as F; f, r = F.quiet_conditions('b'); print(json.dumps(dict(r, failed=f)))"
   ```

6. **用脫離 session 的方式跑（`setsid nohup`）。** SSH 斷線不會影響正在跑的程序。

## 1. 校準第一段（LG1-amend3 之後不跑）

**指令。** `<RES>` 是 build 1f1b4ce 的結果目錄，在 sqlite-lg1 worktree 裡，第一次開跑前建立。格式是 `results/<UTC 日期>-1f1b4ce49413-<config hash>/`，`config.txt` 照 2026-12-22 那次的格式寫：build、harness 和 warmer 的 sha256、`tools/lg1_period1.py plan` 輸出的 sha256，以及版本 b。`results/20261222-d915a7f64553-5808f8f3b4c3/` 只保留 d915a7f 上那次沒開始的嘗試。`<OUT>` 每次嘗試都用一個新目錄：第一次用 `<RES>/period1`，之後依序用 `period1-try2`、`period1-try3`。

```bash
FB=/home/sjie/restored-u03/sqlite-final-batch; L=/home/sjie/restored-u03/sqlite-lg1
OUT=$L/<RES>/period1-try2
cd $L && setsid nohup taskset -c 0-7,16-23 python3 tools/lg1_snapshots.py $FB $OUT > $OUT.snapshots.log 2>&1 < /dev/null &
cd $FB && BENCH_LOCK_WAIT=600 setsid nohup scripts/bench_lock.sh python3 $L/tools/lg1_period1.py run $FB $OUT > $OUT.launcher.log 2>&1 < /dev/null &
```

- **啟動腳本會做的事。** 先確認自己拿到了 lock，再查環境變數，然後做 39 個 dry run，最後查安靜條件。四項都通過才開始第一個 run。進度寫在 `<OUT>/progress.tsv`，結束時不論結果都會寫 `DONE`。
- **快照。** 開始前一次，之後每 10 分鐘一次，結束後再一次，寫在 `<OUT>/snapshots/` 和 `snapshots.jsonl`。快照不符版本 b 的條件時，會寫 `<OUT>/STOP`，啟動腳本在下一個 invocation 之前停下來。
- **期間只回報兩件事：** 進度（`progress.tsv`）和 guard 的欄位。不讀任何 latency 或 dT。

**這一段算完成的條件。** `progress.tsv` 的最後一行是 `period done`，而且沒有 `STOP` 檔。

**作廢時怎麼接。** 有 `STOP`，或是有 runner 失敗（`stopped … exited N`），這一段就作廢（LG1：「the calibration of that period is void」）。目錄保留，不刪除。下一個時段從頭再跑一次第一段，用新的 `<OUT>`。作廢那一段的資料不用於計算門檻。

## 2b. C3（LG1-amend3 c）

**開始前。**
- 舊 runner 的 worktree `/home/sjie/restored-u03/sqlite-c3-old` 停在 e564b5d，沒有 tracked 的修改。它的 harness binary 是從 FB 複製過去的，資料庫和 FB 的 sha256 相同。啟動腳本會自己檢查（`tools/lg1_period2.py` `old_problems`）。
- `<RES>` 是 build 27449ff 的結果目錄，在 sqlite-lg1 裡。`<OUT>` 是 `<RES>/c3`，必須是一個新目錄。

**指令。**

```bash
FB=/home/sjie/restored-u03/sqlite-final-batch; L=/home/sjie/restored-u03/sqlite-lg1; OLD=/home/sjie/restored-u03/sqlite-c3-old
OUT=$L/<RES>/c3
cd $L && setsid nohup taskset -c 0-7 python3 tools/lg1_monitor.py $FB $OUT > $OUT.monitor.log 2>&1 < /dev/null & disown
cd $FB && BENCH_LOCK_WAIT=600 setsid nohup taskset -c 0-7 systemd-run --user --scope --quiet --unit=lg1-c3-$(date +%s) -- \
  scripts/bench_lock.sh python3 $L/tools/lg1_period2.py run $FB $OLD $OUT > $OUT.launcher.log 2>&1 < /dev/null & disown
```

- **啟動腳本會做的事。** 先確認自己拿到 lock、在 app.slice 底下的 scope 裡、環境變數乾淨、舊 worktree 沒問題，再做新 runner 的 dry run。接著記錄安靜條件（`quiet_start.json`），不符也不停。最後等 monitor 開始寫檢查窗，然後依序跑 20 個 invocation。不判斷、不作廢、不重跑。runner 失敗或有 `STOP` 就停下來。結束時不論結果都寫 `DONE`，monitor 看到 `DONE` 也會停。
- **這一段算完成的條件。** `progress.tsv` 的最後一行是 `period done`。
- **報告。** `python3 tools/lg1_reports.py guardrail4 $OUT`。只回報每個 CPU 配置的配對比值範圍，以及是否通過。判定以主要版本為準，敏感度版本並列。

## 2. 校準第二段（含 C7）（LG1-amend3 之後不跑）

**開始前必須先寫好、commit、並檢查過的東西。** 目前都還沒有：

- 第二段的啟動腳本，負責 C2 和 C3：
  - C2 是 `run_r3.py run --configs b100,b14,u_w200 --arms "Dump lead L=0us,Skel lead L=0us,Dump hybrid" --seeds 1,2`。
  - C3 是舊 runner（e564b5d 的 run_r3.py，放在它自己的 worktree）和新 runner 在同一段時間裡交錯跑。兩者用同一個 harness binary（`77e4e937…`）和同一個資料庫。
  - 第一段的快照腳本可以直接沿用。
- 計算門檻與驗證的腳本（LG1〈Rule for the thresholds〉、〈Validation〉），合併兩段的校準半數資料。
- C7 的腳本（LG1〈Positive controls〉：P1–P4 的負載，以及每顆 CPU 一個真的 run_r3 baseline run）。
- smoke 的報告，以及護欄第 4 條的比值範圍報告（LG1〈The smoke run〉、〈Guardrail 4〉）。

**開始前還要確認：** 第一段已經有一次完成、沒有作廢的嘗試。

**順序。**
1. C2 和 C3。
2. 合併兩段資料，計算 `a` 和 `b`，在驗證那一半上算每個 arm 的誤判率。
3. 驗證通過後，把門檻寫進一份暫用的設定（enforce 模式），跑 C7。
4. P4 的 gate 沒有 20/20 時，照 LG1 的 fallback (ii) 把窗口延長到 0.3 s，重算 `a_m,gate`，再跑一次 C7。

**作廢與失敗時怎麼接。**
- 第二段的快照不符條件，或 runner 失敗：第二段作廢，目錄保留，下一個時段重跑整個第二段。第一段的資料仍然有效，因為 LG1 規定每一段各自判斷。
- 樣本數不足（LG1〈Minimum sample counts〉）、驗證沒通過、P1–P3 任何一項失敗，或 fallback (ii) 之後仍然失敗：門檻不能用，停在這裡，結果交給 PI。final batch 不開始。

**這一段完成之後。** 依 LG1〈Output〉，門檻要寫進 `config/load_guard.json` 並 commit，然後才能開始 final batch。1f1b4ce 的 `scripts/cpu_guard.py` 已經照 LG1 的形狀 (i) 實作，每個量測各有 `a_gate_ms`、`a_span_ms` 和 `b_ms_per_s`。所以 `tools/lg1_thresholds.py` 輸出的 `thresholds` 可以原樣寫進去：一個只改 `config/load_guard.json` 的 commit，放在 1f1b4ce 之上，final batch 就在那個 commit 上跑。harness 和資料庫都不變。設定檔裡任何其他形狀或值都會被 cpu_guard 拒絕，例如 NaN、Infinity、字串、布林、負數、重複的鍵。

## 3. final batch

**開始前：**
- 上面〈每一段開始前都要檢查〉的第 1 到 4 項和第 6 項。LG1-amend3 之後，安靜條件（第 5 項）不是開始的條件。
- C3 已經通過（LG1-amend3 c）。
- `config/load_guard.json` 維持 `"thresholds": null`，guard 是 record 模式（LG1-amend3 b）。final-batch worktree 停在 build 27449ff。
- worktree 裡不能有校準留下的任何檔案。校準的輸出都在 sqlite-lg1，不在這裡。
- monitor 先開始寫，輸出目錄在 sqlite-lg1，不在 final-batch worktree 裡。batch 結束後，在那個目錄寫 `DONE`，monitor 就會停：

  ```bash
  FB=/home/sjie/restored-u03/sqlite-final-batch; L=/home/sjie/restored-u03/sqlite-lg1
  M=$L/<RES>/final-monitor; mkdir $M
  cd $L && setsid nohup taskset -c 0-7 python3 tools/lg1_monitor.py $FB $M > $M.log 2>&1 < /dev/null & disown
  ```

**指令。** 入口腳本會自己透過 bench_lock.sh 重新執行一次。

```bash
cd /home/sjie/restored-u03/sqlite-final-batch
setsid nohup taskset -c 0-7 systemd-run --user --scope --quiet --unit=final-batch-$(date +%s) -- \
  python3 scripts/final_batch.py run --commit <COMMIT> --quiet-check off \
  > <log> 2>&1 < /dev/null &
python3 scripts/final_batch.py status        # 看進度
```

- **和校準一樣在 scope 裡跑（LG1-amend2 c2）。** `systemd-run --user --scope` 讓 batch 在 `user@2003.service/app.slice` 底下的 scope 裡跑，和校準的 launcher 一樣。`taskset -c 0-7` 只是讓 systemd-run 本身落在 0–7；入口腳本經過 bench_lock.sh 重新執行時，會換到量測用的 CPU。
- **`--quiet-check off`（LG1-amend3 b）。** 不再要求安靜條件。`batch.json` 會記錄 `off`。LG1-amend3 不需要預約時段，所以不加 `--max-blocks`，十個 block 一次跑完，約 57.2 h（LG1-amend2 d）。
- **等待時的狀態（LG1-amend2 c）。** record 模式下 gate 不會等待，所以不會出現這些行。gate 等待時，會在 batch 目錄的 `log.tsv` 寫 `gate waiting`：開始時一行，之後每 5 分鐘一行，結束時寫 `gate clear`。`tail -f <batch 目錄>/log.tsv` 就看得到。
- **配合時段長度（LG1-amend3 之後不用）。** `--max-blocks <N>` 讓 batch 跑完 N 個 block 就在 block 之間停下來。依 LG1-amend2 d 的實測，每個 block 大約 5.7 h（原估計 3.1 h），所以 `<N>` 取「時段長度 ÷ 3.1 h」再無條件捨去，並且依上面的建議多留餘裕。
- **block 開始時的等待（LG1-amend3 之後不適用：`--quiet-check off` 不查）。** 每個 block 開始前，入口腳本都會查安靜條件；不符時，它每 60 s 再查一次，直到符合為止。這是入口腳本原本的設計，只發生在時段之內。如果時段快結束了，它還在等待，就停止它。下一個時段用同一個指令續跑。

**續跑和作廢。**
- batch 目錄預設是 `results/final-<COMMIT 的前 12 碼>`，所以續跑時用同一個指令就會接上。已完成的 block 會跳過。
- 某個 block 作廢時，`run` 會停下來（結束碼 VOID_EXIT）；某個 runner 失敗時也會停下來（結束碼 1）。兩種情況都要再下一次同一個指令，那個 block 會在新的 `attempt-N` 目錄重跑，舊的目錄保留。被中斷的 block 也一樣。
- 直譯器或 shell 在 block 進行中被換掉時，那個 block 作廢，之後的續跑和 finalize 照樣繼續，變化會記錄下來（PI 決定，2026-12-22）。
- 十個 block 都完成之後，執行 `python3 scripts/final_batch.py finalize --commit <COMMIT> --write-manifest`。

## 4. R5

R5 登記後再加進本計畫，內容包括：護欄第 4 條的同日比對（新舊 binary 在同一天交錯跑，margin 事先登記），以及 R5 batch 本身。

## 作廢與失敗時的接續，總表

| 狀況 | 這一段 | 下一步 |
|---|---|---|
| 開始前的檢查不符 | 不開始 | 回報 PI，等下一個時段 |
| 第一段的快照不符條件，或 runner 失敗 | 第一段作廢，目錄保留 | 下一個時段重跑第一段，用新目錄 |
| 第二段的快照不符條件，或 runner 失敗 | 第二段作廢，第一段仍然有效 | 下一個時段重跑第二段 |
| 驗證沒通過、樣本數不足，或 P1–P3 失敗 | 門檻不能用 | 交給 PI，final batch 不開始 |
| final batch 的某個 block 作廢、失敗或被中斷 | 只有那個 block 作廢，`run` 停下來 | 在時段內再下一次同一個指令，那個 block 會在新的 attempt 重跑 |
| 時段結束時，final batch 還沒跑完 | 在 block 之間停下（`--max-blocks`） | 下一個時段續跑 |
