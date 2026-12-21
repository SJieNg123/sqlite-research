> **DRAFT. 不算登記。** 這份草稿放在 `prereg/drafts/`，可以修改。登記時把這個方框之後的全文另存為 `prereg/R2b.md` 並 commit，之後不再修改。`build.sh r2` 只認 `prereg/R2*.md`。

# R2b：AWS Lambda 上，資料庫在 init 時複製到 /tmp 後各 prefetch 計畫的 end-to-end 成本

> 起草：2026-12-05；登記版改寫：2026-12-21。前提同 R2a：#4 對 Lambda 的預測已 commit（17927e6）、fsdiag 結果已填入、「待 PI 定」已決定、#3 的 dispatch mode 已移植進 R2 handler。本檔 commit 之後才能跑。PI 在 2026-12-21 決定 R2a 與 R2b 的登記和工作站的 final batch 分開，Lambda 的計時 batch 可以先跑。

## 要跑的程式（釘住的 commit）

R2_HANDLER_COMMIT=5bf0ec095d1ee0cfb0268978bf3645bd0301e949

與 R2a 相同的 commit、相同的 `build.sh r2` 與 `build_gate.py` 檢查（見 R2a〈要跑的程式〉）。兩份 prereg 寫的是同一個 commit。

## 要回答的問題（只有這一個）

同 R2a，但函式在 init 時把資料庫從 package 複製到 /tmp，之後的 handle 與查詢都用這份複本。/tmp 不經過 squashfs 解壓，所以這一組測的是：page 層級的選擇在被限速的 CPU 上還有沒有用。

## state 的定義：R2b-cold

init 複製完之後，複本的頁還在 page cache 裡，不是 cold。fsdiag 決定了用哪一種 state（`results/20261207-ccf5b168b104-56693e0f7336/`）：**R2b-cold 成立，兩種記憶體大小都用 `--tmp-cold dontneed`。**

- **fsdiag 的結果。**
  - /tmp 是 `/dev/vdd` 上的 ext4（`data=writeback`），`tmp_file.controls.usable` 為真。
  - fsync 加整檔 DONTNEED 之後，16 個探測全部是 miss。
  - `tmp_file.dontneed` 的 DONTNEED 組全部 miss、control 組全部 hit。
  - ext4 上 WILLNEED 只填被提示的那一頁。
- **每個點的做法。** init 依序：複製、fsync、整檔 `POSIX_FADV_DONTNEED`，然後開 handle。開 handle 讀到的 page 1 與 schema 頁會再熱起來，這一點和 R2a 相同。但 /tmp 是 page 粒度，root 以外的 interior 仍是冷的。
- **每個點的確認。** DONTNEED 之後、開 handle 之前，handler 探測一個沒有任何 plan 或查詢會讀的 index leaf 頁（bundle 的 `cold_sentinel_offset`）。探測沒有碰到 device（`tmp_cold_verified` 為假）的點不算 `measured_valid`。
- **為什麼不量 copy-warm。** 複製完、DONTNEED 之前，128 MB 時 16 個探測有 10 個已經是冷的，256 MB 時 16 個全熱，所以 copy-warm 在兩種大小是不同的 state，這也是不量它的理由。
- **為什麼用 DONTNEED。** /tmp 沒有「開新環境」以外的辦法讓複本變冷，而新環境一定會重新複製。

## 組別、指標、聚合、判定規則

與 R2a 相同：
- 同樣的 arm（14 個計畫，加上 baseline）、workload、seed、M 軸（m = 100，M ∈ {1, 10, 100}）、記憶體、pragma、chunk 大小與系統呼叫；
- 同一份排程（`driver.py schedule SCHEDULE.json`，參數寫死在釘住的 driver 裡）、同樣的有效性條件與續跑規則；
- 同樣的主要指標 R(M)、bootstrap 方法（亂數種子 20261221）與 |R| < 0.10 的判定表；
- 同樣的作廢率規則。

函式是 `r2-tmp-m128` 與 `r2-tmp-m256`，和 R2a 的函式在同一份排程裡交錯執行。點數是 14,400 點、7,200 對：每個 (pragma, seed, rep) 有 2 種記憶體 × 3 個 workload × 6 個非 lead arm，加上 /tmp 的 84 個 L 值，再乘以 2 種 pragma × 10 個 seed × 3 個 rep。

兩種 SQLite 設定（`harness`、`sqlite_default`）都跑，依 PI 2026-12-18 的決定（CLAUDE.md Decisions 第 8 項），費用與 R2a 一起估（R2a〈Lambda 計時 batch 的費用估算〉）。

**L 網格**用規則 B（見 R2a〈組別〉），t_deliver 取 #4 對 /tmp 的預測（17927e6）。/tmp 的 hi/lo 是 4.9 到 9.6，所以每個 lead plan 都取兩端，L ∈ {0} ∪ {0.5, 1, 2} × lo ∪ {0.5, 1, 2} × hi。兩種記憶體的值相同（ms）：

| workload/plan | t_deliver [lo, hi] | L |
|---|---|---|
| A/Dump | [2.013, 16.429] | 0, 1.006, 2.013, 4.026, 8.214, 16.429, 32.858 |
| A/Skel | [0.041, 0.389] | 0, 0.02, 0.041, 0.081, 0.195, 0.389, 0.778 |
| B/Dump | [2.015, 16.448] | 0, 1.007, 2.015, 4.029, 8.224, 16.448, 32.897 |
| B/Skel | [0.041, 0.389] | 0, 0.02, 0.041, 0.081, 0.195, 0.389, 0.778 |
| C/Dump | [0.233, 1.826] | 0, 0.117, 0.233, 0.467, 0.913, 1.826, 3.652 |
| C/Skel | [0.022, 0.108] | 0, 0.011, 0.022, 0.044, 0.054, 0.108, 0.216 |

**額外的有效性條件**：每個點的 init 必須在 Lambda 的 init 限制內完成，REPORT 必須有 `Init Duration`。複製 103 MB 若在 128 MB 超出 init 限制，該記憶體大小的 R2b 作廢並回報，不改設計重跑。

## 預測（先於資料寫下，不用任何 Lambda latency）

/tmp 是 block device 上的 ext4（fsdiag），delivery 與工作站相同，是 async 的 per-page readahead，只是 CPU 被限速。

**登記的方向預測只涵蓋 M = 1 與 serial-perpage arm**：A、B 的 `Skel serial-perpage` 與 `Skel+10 serial-perpage` 會降低 T_1（CI 上界 < −0.10），`Dump serial-perpage` 會增加 T_1（CI 下界 > +0.10），兩種記憶體、兩種 pragma 都一樣。這是工作站上的排序。

其他格子不登記方向，包括：
- C；
- `Dump-N`；
- chunked、hybrid、lead arm；
- M = 10、100。

它們照判定表分類，與 #4 的 held-out 預測並列回報。

## 兩種結果各自對論文的影響

- **符合工作站排序**：論文在 Lambda 上的 guidance 可以寫成「資料庫放 /tmp 時，結論成立；留在 package 時見 R2a」。複製本身的成本（`Init Duration` 的差）要一起報。
- **不符**：工作站排序在被限速的 CPU 上不成立，論文的 portability 段落要改寫，由 PI 決定範圍。

## 完成條件

同 R2a。
