> **DRAFT. 不算登記。** 這份草稿放在 `prereg/drafts/`，可以修改。登記時另存為 `prereg/R2b.md` 並 commit，之後不再修改。`build.sh r2` 只認 `prereg/R2*.md`。

# R2b：AWS Lambda 上，資料庫在 init 時複製到 /tmp 後各 prefetch 策略的 end-to-end 成本

> **草稿，未登記。** 前提同 R2a：#4 對 Lambda 的預測已 commit、fsdiag 結果已填入、「待 PI 定」已決定，commit 之後才能跑。
> 起草：2026-12-05。repo rev `89d7c16`。

## 要回答的問題（只有這一個）

同 R2a，但函式在 init 時把資料庫從 package 複製到 /tmp，之後的 handle 與查詢都用這份複本。/tmp 不經過 squashfs 解壓，所以這一組測的是：page 層級的選擇在被限速的 CPU 上還有沒有用。

## state 的定義：取決於 fsdiag

init 複製完之後，複本的頁還在 page cache 裡。這個 state 不是 cold，所以 R2b 只能是下面兩者之一，由 fsdiag 的結果決定，commit 前選定，選定後不改：

- **R2b-cold**：fsdiag 證明 /tmp 上 `fsync` 加整檔 `POSIX_FADV_DONTNEED` 能清掉頁。判準是 `tmp.after_fsync_dontneed_probe_read_bytes` 的 16 個探測全部大於 0，`tmp_file.dontneed` 的 DONTNEED 組全部大於 0、control 組全部等於 0，而且 `tmp_file.controls.usable` 為真。這時排程用 `driver.py schedule --tmp-cold dontneed`：複製、fsync、DONTNEED，然後開 handle。開 handle 讀到的 page 1 與 schema 頁會再熱起來，這一點和 R2a 相同，但 /tmp 是 page 粒度，root 以外的 interior 仍是冷的。
  每個點另外逐點確認：DONTNEED 之後、開 handle 之前，handler 探測一個沒有任何 plan 或查詢會讀的 index leaf 頁（bundle 的 `cold_sentinel_offset`）。探測沒有碰到 device（`tmp_cold_verified` 為假）的點不算 `measured_valid`。
- **R2b-copy-warm**：fsdiag 證明清不掉，或 `read_bytes` 不可用。這時排程用 `driver.py schedule --tmp-cold none`，函式用 `tmp_cold=none`，量的是「複製完、page cache 留下多少就是多少」的 state，論文必須用這個名字描述它。fsdiag 的 `tmp.after_copy_probe_read_bytes` 告訴我們複製後還剩多少是冷的。若 256 MB 時 16 個探測全為 0，256 MB 那一格沒有 cold data 可量，只報描述，不判定。

**fsdiag 的結果（`results/20261207-ccf5b168b104-56693e0f7336/`）：R2b-cold 成立，兩種記憶體大小都用 `--tmp-cold dontneed`。** /tmp 是 `/dev/vdd` 上的 ext4（`data=writeback`），`tmp_file.controls.usable` 為真；fsync 加整檔 DONTNEED 之後 16 個探測全部是 miss；`tmp_file.dontneed` 的 DONTNEED 組全部 miss、control 組全部 hit。複製完、DONTNEED 之前，128 MB 時 16 個探測有 10 個已經是冷的，256 MB 時 16 個全熱，所以 copy-warm 在兩種大小是不同的 state，這也是不量它的理由。ext4 上 WILLNEED 只填被提示的那一頁。

DONTNEED 是 R2b-cold 的主要清冷方式，因為 /tmp 沒有「開新環境」以外的辦法讓複本變冷，而新環境一定會重新複製。

## 組別、指標、聚合、判定規則

與 R2a 相同：同樣的策略、workload、seed、記憶體、pragma、dispatch、排程方式、有效性條件、主要指標 R、bootstrap 方法與 |R| < 0.10 的判定表。函式是 `r2-tmp-m128` 與 `r2-tmp-m256`，和 R2a 的函式在同一份排程裡交錯執行。

兩種 SQLite 設定（`harness`、`sqlite_default`）都跑，依 PI 2026-12-18 的決定（main 的 CLAUDE.md Decisions 第 8 項），前提是費用在預算內。L 網格與 R2a 相同，用規則 B（R2a〈組別〉的 Lambda L 網格）：t_deliver 取 #4 對 /tmp 的預測（17927e6），/tmp 的 hi/lo 是 4.9 到 9.6，所以每個 lead plan 都取兩端，L ∈ {0} ∪ {0.5, 1, 2} × lo ∪ {0.5, 1, 2} × hi，具體值見 `prereg/design/r2_lead_grid.out` 的 B 欄（Decisions 第 3 項）。費用和 R2a 一起估，見 R2a 的〈Lambda 計時 batch 的費用估算〉。

額外的有效性條件：每個點的 init 必須在 Lambda 的 init 限制內完成，REPORT 必須有 `Init Duration`。複製 103 MB 若在 128 MB 超出 init 限制，該記憶體大小的 R2b 作廢並回報，不改設計重跑。

## 預測（先於資料寫下，不用任何 Lambda latency）

/tmp 的檔案系統與 page 粒度由 fsdiag 確認。若它是 block-device 上的 ext4，delivery 與工作站相同，是 async 的 per-page readahead，只是 CPU 被限速。**我預測 R2b-cold 下，A、B 的 `Skel` 與 `Skel+10` 會降低 e2e_warm（CI 上界 < −0.10），`Dump` 會增加（CI 下界 > +0.10）**，也就是工作站上的排序。R2b-copy-warm 下我不做預測。

## 兩種結果各自對論文的影響

- **R2b-cold 符合工作站排序**：論文在 Lambda 上的 guidance 可以寫成「資料庫放 /tmp 時，結論成立；留在 package 時見 R2a」。複製本身的成本（`Init Duration` 的差）要一起報。
- **不符**：工作站排序在被限速的 CPU 上不成立，論文的 portability 段落要改寫，由 PI 決定範圍。
- **R2b-copy-warm**：只能描述，論文不能說在 /tmp 上量到 cold state 的效果。

## 完成條件

同 R2a。
