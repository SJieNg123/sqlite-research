# HC1 修訂 1：Lambda 上的 chunk_pages 改成 32，和工作站相同

> **已登記。** 本檔修訂 `prereg/HC1.md`（commit `d85d261`），不修改它。依護欄第 1 條，commit 後不再修改。
> 起草並登記：2026-12-13，使用者決定。repo rev `5faa812`（r2-lambda）。

## 修訂的內容

HC1 的判定規則給出 Lambda 的 `chunk_pages` = 128（`results/20261212-1f9096479050-163031abaf6c/summary.json`）。本修訂取代這個用法：**Lambda 上的 chunked 送出每次 32 頁，和工作站相同。** R2 handler 的 plan 與 Lambda batch 的排程都用 `chunk_pages` = 32。

HC1 的量測結果不變，也不重跑：squashfs 與 /tmp 在 128 MB 和 256 MB 下，一次 hint 涵蓋 128 頁以內都全部讀進。所以 32 頁在 Lambda 上是安全的，每次 hint 都會完整讀進。

## 理由

1. **32 頁等於一個 squashfs block（128 KiB）。** chunk 對齊 block 時，一次 hint 正好對應一次 block 解壓。chunk 是從每段相鄰頁的開頭往後切，不對齊 block，所以這一點只在 chunk 對齊時成立。在 bundle schema 3 的 plan 上數（30 個 workload × seed，R2 handler 的 `Hints`）：
   - `Dump`：滿 32 頁的 chunk 有 2,893 個，其中 2,670 個（92%）落在一個 block 內。
   - `Dump-Skel`（hybrid 的 bg 集合）：滿 32 頁的 chunk 有 2,760 個，其中 2,753 個跨兩個 block。

   squashfs 每個 block 只解壓一次（H-sync，整個 block 進 page cache），所以跨 block 不會讓解壓次數超過不同 block 的數量。只是一次 hint 可能碰到兩個 block。
2. **兩個平台的 window-chunked 送法變成同一個 plan 定義。** 工作站的 harness（`benchmark_harness.c` 的 `plan_build`）與 R2 handler（`Hints`）用同樣的切法，W 也相同。
3. **落在 #4 已校準的 c_dispatch 範圍內（k ≤ 32），不需要新校準。** `prereg/R4-calib.md` 的 c_dispatch 校準 k ∈ {1, 8, 32}。修訂 5 量了 k > 32，但那些點不進模型（`prereg/drafts/R4-calib.md` 的「修訂 5 與 async_bulk」）。這裡說的只是 k 的範圍。c_dispatch 在工作站上用 `POSIX_FADV_WILLNEED` 校準，Lambda 上的送法是 `madvise(MADV_WILLNEED)`，squashfs 上的解壓在呼叫內同步發生（HC1 的 `read_bytes_in_call`）。這些差異怎麼進 Lambda 的預測，由 #4 處理，不在本修訂範圍。

## 登記時 Lambda 上沒有任何計時資料

本修訂在 Lambda 上有任何計時資料之前登記。依據（2026-12-13 查）：

- r2-lambda 上 Lambda 的結果目錄只有兩個，都不記時間：
  - `results/20261207-ccf5b168b104-56693e0f7336/`（fsdiag，R2a 註明不記錄任何時間）；
  - `results/20261212-1f9096479050-163031abaf6c/`（HC1，`hintcap_ingest.py` 檢查過記錄裡沒有時間欄位）。
- 計時版的 package 從沒打包過。`build.sh r2` 要求 HEAD 有 `predictions/` 裡的 Lambda 預測，而 r2-lambda、r3-overlap、r4-costmodel 與 main 的 HEAD 都沒有。
- HC1 與 fsdiag 的 invoke 都不 tail log，CloudWatch log group 都在 teardown 時刪除，沒有下載，也沒有讀。

## 影響

- `prereg/drafts/R3.md`（r3-overlap）與 `prereg/drafts/R2a.md`（r2-lambda）改成「兩個平台都是 32；Lambda 上 128 頁以內無上限（HC1）」。
- r4-costmodel 的 `predict_lambda` 目前用 `LambdaHint(full_up_to=128, chunk_pages=128)`（r4-costmodel 的 `.audit`，2026-12-12，merge 82ee177）。要改成 `chunk_pages=32`，由 #4 的 session 處理。
- 每段 plan 的 hint 次數會增加：`Dump` 從 770 次變成 2,921 次，`Dump-Skel` 從 940 次變成 3,062 次（30 個 workload × seed 的合計）。
