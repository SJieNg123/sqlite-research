# HC1：Lambda 上一次 MADV_WILLNEED 範圍 hint 最多讀進幾頁（只看駐留，不計時）

> **已登記。** 依護欄第 1 條，本檔 commit 之後才能部署與執行；commit 後不再修改，需要變更時另開新的 prereg 並寫明原因。
> 起草：2026-12-12。repo rev `1ba9084`（r2-lambda）；DB `pipeline/preparation/layout_rewriter/runs/test.db`，S_db = 107,851,776 B。
> 程式：`deployment/lambda/r2/hintcap.py`（量測）、`deployment/lambda/r2/hintcap_ingest.py`（檢查與判定），步驟見 `deployment/lambda/r2/RUNBOOK-hintcap.md`。

## 要回答的問題

R2 handler 的 chunked 送出對每段相鄰頁發一次 `madvise(MADV_WILLNEED)`，每段最多 `chunk_pages` 頁。工作站上一次 hint 最多讀進 `read_ahead_kb × 1024 / 4096` 頁（128 KB 時 32 頁），呼叫照樣回傳成功，多出的頁不會讀進來（#4 的發現，`.audit` 2026-12-11 的稽核）。Lambda 上的上限是多少？分 package（`/var/task`，squashfs）與 `/tmp` 兩種 storage，128 MB 與 256 MB 兩種記憶體各量一次。結果決定 Lambda batch 裡 chunked 模式的 `chunk_pages`。

## 不計時

Lambda 是 #4 的 held-out 平台。本量測不記錄任何時間欄位，不讀 REPORT line，invoke 不 tail log，CloudWatch log group 不下載、不讀，teardown 時刪除。記錄裡只有頁、block、byte 的數量。`hintcap_ingest.py` 會遞迴檢查記錄裡沒有任何名稱像時間的欄位，有的話拒收。hint 之後等 0.5 s 讓非同步讀入完成，這個等待不記錄。

## 量法

mincore 在 Lambda 回 EPERM，所以沿用 fsdiag 的做法：在設了 `POSIX_FADV_RANDOM` 的 fd 上 pread 一個 4 KB 頁，`/proc/self/io` 的 `read_bytes` 不變就算駐留，增加就算缺頁。

- **hint**：與 R2 handler 相同的 `MAP_SHARED`、`PROT_READ` 映射，一次 `r2_deliver_willneed_ranges`（handler 的 C 迴圈）送一段 k 頁。C 迴圈寫出的時間戳不讀進記錄。
- **k**：0（對照，不送 hint）、1、8、32、64、128 頁。
- **起點**：`aligned` 落在 128 KB 邊界；`cross` 落在邊界前 4 頁，所以範圍跨 block 邊界。
- **重複**：每格 3 次，每次用一個沒碰過的 2 MB slot（seeded 隨機順序），量完用 `POSIX_FADV_DONTNEED` 丟掉該 slot。
- **tmp**：先複製到 `/tmp`、fsync、整檔 DONTNEED。探測從範圍前 4 頁到範圍後 64 頁的每一頁。單位是頁。
- **package**：squashfs 缺頁時整個 128 KB block 一起解壓（fsdiag 量到 128 KB），會把同一 block 的其他頁一起帶進來，所以每個 block 只探一頁。範圍涵蓋到的 block 探它在範圍內的第一頁，其他 block 探 block 開頭。單位是 block。
- 每個 invocation 都是該函式的第一次（`deploy.sh hintcap` 拒絕重用已存在的函式），所以 package 一開始是冷的。

## 有效性（任何一條不成立，該筆記錄無效）

1. 函式沒有回錯誤，`error` 為空。
2. `read_bytes` 對照可用：4 個未碰過的頁，第一次讀 > 0，緊接著重讀 = 0。
3. k = 0 的每個探測都是缺頁。
4. k > 0 的每次 `madvise` 都回 0（`accepted` = 1）。
5. 每個 (k, 起點) 都有記錄。
6. 收件時：`invocation` = 1；`storage`、`mem_mb`、函式名與檔名一致；記錄裡的 MANIFEST sha256 與 git_head 和打包的 zip 一致；`codesha_hintcap.txt` 四個函式都是 expected = zip = deployed，且沒有 `!!!` 行；最後一份 teardown 記錄寫著 `left: 0 log groups, 0 functions`；記錄裡沒有時間欄位。

## 指標

每次試驗：範圍內從第一頁（tmp）或第一個 block（package）起連續駐留的數量；範圍內全部駐留記為 `full`。

每筆記錄的上限 `max_full_k`：從 k = 1 往上，某個 k 的 6 次試驗（2 種起點 × 3 次）全部 `full`，且比它小的 k 也都全部 `full`，取最大的這種 k。k = 1 就不全 `full` 時記 0。

## 判定規則

- Lambda 的 `chunk_pages` = 4 筆記錄 `max_full_k` 的最小值。四筆都有效才給建議。
- 任何一筆無效：不給建議，照實回報原因。重跑要另開新的 prereg。
- 最小值是 128：表示測到的範圍內沒有上限。建議 128，並註明更大的值沒有測。
- 最小值是 0：連一頁的 hint 都沒有讀進來。chunked 模式在 Lambda 上不成立，回報給 PI，不自行改模式。
- 工作站的 R3 設定（`chunk_pages` = 32）不受本結果影響。

另外照實回報、不進判定：範圍後面多讀進來的頁或 block 數（`resident_after`）、範圍前的駐留數、每次 hint 在呼叫期間計入的 `read_bytes`，以及兩種記憶體之間的差異。

## 本機的預期（工作站，xfs，`read_ahead_kb` = 128，不是 Lambda）

2026-12-12 在工作站用同一支程式跑過，經 `scripts/bench_lock.sh`：tmp 與 package（本機 xfs 上的冷檔案）的 `max_full_k` 都是 32，k = 64 與 128 時範圍內都只讀進前 32 頁。Lambda 上的 squashfs 與 `/tmp` 是不同的檔案系統，這只說明程式量得出上限，不是對 Lambda 的預測。
