# R3 與 #4 規格的用語對照

> 2026-12-11。對照 `prereg/drafts/R3.md`（〈預測〉、〈與 #4 的介面〉）、`prereg/design/r3_cumulative_model.py` 與 `notes/costmodel-spec.md`（be931f6；f33edac 加上 §1 的換算公式）。只列出不一致與對應關係，**不改任何實作**。header 規則還在等 #4 的 C 驗證，相關的列都標為「待定」，驗證結果轉來之後再補上對照。

分類：
- **名稱**：指的是同一件事，只是名字、寫法或參數形式不同，改名就能對齊。
- **定義**：意思或資料來源不同，對齊時要決定採用哪一邊，可能影響預測或判定。
- **一致**：已經對齊，列出來是為了完整。
- **待定**：等 #4 的 C 驗證。
- **已決定**：PI 或使用者已決定對齊方式，寫進 R3。

## dispatch plan 與量測量

| R3 | 規格 | 分類 | 說明 |
|---|---|---|---|
| `fg`、`fg_hint`、`bg`、`bg_hint`、`bg_lead_us` | foreground page set、foreground hint form、background page set、background hint form、background lead time L | 名稱 | 五欄一一對應。R3 的 L 以 µs 計；規格沒寫單位。 |
| L（lead） | L（lead）與 `L_miss`（冷讀成本） | 名稱 | 規格同時用 L 和 `L_miss`，R3 只有 lead 叫 L。放在一起容易混淆。 |
| `perpage`、`chunked`（W = 32） | hint form（pages per call）；chunked hint 不論幾頁都算一次呼叫 | 一致 | |
| lead-L（舊稱 init-L） | init-lead plans | 名稱 | |
| cum(M) = t_end[M] − t0 | T_x(M)：前 M 個 query 的累積 end-to-end 時間，含 delivery | 定義 | R3 的 t0 是 request 開始；L > 0 時，helper 在 t0 之前做的工作不算進 cum(M)。規格說「delivery included」，lead plan 的 delivery 有多少算進 T，要用 s 來表達。 |
| R(M) = cum_arm / cum_ref − 1；負值代表變快；ref 有 baseline 和 `Skel` serial-perpage 兩個 | dT(P, M) = T_baseline − T_P；正值代表變快；只對 baseline | 已決定 | 2026-12-11 決定：規格維持預測差值。對其他 ref Q 的差值是 dT(P) − dT(Q)；比值是 R_pred = (dT(Q) − dT(P)) / T̃_Q，分母用同一格實測的 Q 中位數。兩個 ref 的公式與 margin（|R| < 0.10）寫在 R3〈判定規則〉。 |
| M*：網格上最小的 M，使該 M 與所有更大的網格 M 都依 CI 判為「降低」 | crossover M*：dT 第一次變正的最小 M（點預測） | 定義 | R3 要求之後一直維持、依 CI、只看網格點，而且兩個 ref 各算一次；規格只看符號第一次改變，M 是連續的。 |
| 判定類別：降低、增加、等價、未定（margin 0.10） | best region：no-prefetch、small set（Skel family）、bulk（Dump family） | 定義 | 判的是不同的量。R3 沒有 region，規格沒有 margin 和類別。 |
| M 網格 {1, 2, 5, 10, 20, 50, 100}；Lambda {1, 10, 100} | Lambda M ∈ {1, 10, 100}；工作站沒有規定 | 一致 | |
| CPU 配置 a、b100、b14 | unrestricted、CPUQuota 7% 的 100 ms 與 14.3 ms 週期 | 定義 | 名稱可以直接對應。但 R3 的配置 a 把 helper 放在另一個核心（CPU 11），規格的 unrestricted 沒說 helper 放哪裡。配置 b 的 L 無法控制（R3〈待 PI 定〉第 6 項），規格沒有提到。 |

## cold_reads() 與頁模型

| R3 | 規格 | 分類 | 說明 |
|---|---|---|---|
| `cold_reads(storage, plan, paths, resident0) -> (deliver_reads, [k_i])` | `cold_reads(storage, plan, paths)`：每個 query 在 request path 上的 cold read events | 名稱 | 參數與回傳不同。規格沒有 `resident0`（R3 用它表示送 plan 之前已駐留的頁）；規格只回傳每個 query 的 events，送 hint 時的同步冷讀另外由 U_sync 表示。 |
| `k_i`：第 i 個 query 的冷讀**次數** | 每個 query 的 cold read **events**，event 有種類 | 定義 | 規格的 header read 分成三種 event，前兩種各自校準 `L_miss`；R3 的 `k_i` 只是次數，所有 miss 共用一個 `c_miss`。event 種類本身屬於 header 規則，見下面的待定列。 |
| R3 沒有 K；是 Σ k_i 與 baseline 的差 | K(P, M) = baseline 在 M 個 query 內的 events 減去 P 的 events | 名稱 | 規格的 K 可以由 R3 的 k_i 推得。 |
| `deliver_reads`（`cold_reads` 的第一個回傳值） | U_sync(P)：在 hint 呼叫內同步完成的 cold read events | 一致 | 工作站是 0，squashfs 是 plan 碰到的冷 block 數（H-sync）。 |
| `Storage` 值 `"mmap_ra32"`、`"pread_head12"`、`"squashfs_128k"` | storage type：mmap、pread、squashfs | 名稱 | |
| `mmap_ra32`：每次 fault 帶進以該頁為中心的 32 頁 | mmap 列：一次 major fault 帶進 32 頁的 read-around | 一致 | 不含 header 的部分；header 見待定列。 |
| 「冷讀」、「miss」 | 「cold read event」（一次 event，不是一頁） | 名稱 | mmap 的一次 event 就是一次 fault，帶進 32 頁。 |
| `pread_head12`：第一個 op 讓 pages 1 到 12 駐留 | pread 列與 H1 到 H3：header read 帶進 1 到 4，下一次讀 page 2 才帶進 5 到 12，hint 會改變這兩步 | 待定 | 等 #4 的 C 驗證，結果轉來後再對照。 |
| mmap 沒有 header 特例 | header event 的三種種類 | 待定 | 規格第 3 節沒有說 H1 到 H3 只適用於 pread。等同一個驗證。 |

## 成本參數與 cum_latency

| R3 | 規格 | 分類 | 說明 |
|---|---|---|---|
| `cum_latency(costs, plan, deliver)`：cum(1..M) = D + F + Σ (c_warm + c_miss · k_i) | 沒有對應；模型是 dT = K · L_miss − s · D | 定義 | R3 需要每個 arm 的絕對時間（R 的分母），規格只算差值，所以 F 和 c_warm 在規格裡會相消，R3 卻需要它們。 |
| `c_miss`：每次 miss 的時間，用同一 seed 的 unified_v7 baseline 第一個 query 反推；`sqlite_default` 再乘以 0.5、1、2 | `L_miss`：每種 event 一次的時間，只能來自工作站 microbenchmark | 定義 | 名稱和資料來源都不同。R3 的 `c_miss` 是從 batch 結果反推的，規格第 4 節禁止這種做法；R3〈預測〉已經標明它只是設計參考。 |
| D：`fg` 的送出時間，取自 unified_v7 的 e2e_warm − fq，含讀頁清單 | D(P) = c_fixed + N(P) · c_dispatch + U_sync(P) · L_miss | 定義 | 符號相同。R3 的 D 是量測值，規格的 D 是模型；R3 的 D 含讀頁清單的時間，大約對應規格的 c_fixed。 |
| `Costs` 的「每頁 hint 成本」 | `c_dispatch`：每次 hint **呼叫**的成本，依 hint form 分開 | 定義 | 一個以頁計，一個以呼叫計。chunked 一次呼叫最多 32 頁，兩者不能互換。 |
| F：第一個 query 的固定成本（Dump 的 fq − c_warm） | 沒有對應；`c_fixed` 是 **delivery** 的固定成本 | 定義 | 名字相近但意思不同。F 在 dT 裡相消，R3 的比值需要它。 |
| `c_warm`：一個全部命中的 query 的時間 | 沒有對應 | 定義 | 同上：在 dT 裡相消，R 需要它。 |
| overlap、hybrid、lead 的上下界：下界是 `bg` 在 t0 時已全部駐留、D = 0；上界是 `bg` 完全沒幫上忙（baseline 曲線；hybrid 是 `Skel` serial 曲線） | s ∈ [0, 1] 的區間，兩端都假設 K 全部實現 | 定義 | 規格的 s = 1 那一端是「好處全拿，D 全算在 request 上」；R3 的上界是「`bg` 沒有及時送到，完全沒有好處」。規格假設 `bg` 的頁一定在用到之前送到，R3 不做這個假設，所以 R3 的區間比較寬。 |

## 預測的交付

| R3 | 規格 | 分類 | 說明 |
|---|---|---|---|
| 登記前，`predictions/` 要有工作站 R3 每一格的預測 | `predictions/heldout.json`；工作站 R3 配置要不要列為 held-out，是第 9 節 open item 2 | 定義 | R3 的登記流程預設 open item 2 的答案是「列入」。PI 若決定不列入，R3 就沒有登記用的預測來源。 |
| R3 的判定需要每格的 R 與類別 | `heldout.json` 的欄位 `{config_id, platform, storage, plan, M, dT_point, dT_interval, best_region, crossover_M}` | 已決定 | 由 R3 在判定時換算（見上面 R 那一列）。`heldout.json` 不加欄位；換算需要的分母是實測值，以 `Skel` 為 ref 時用 `Skel` 自己的 dT。 |

## 對齊前要決定的事（依影響大小）

1. ~~R3 判比值、規格預測差值~~：**已決定**（2026-12-11）。預測維持差值，R3 判定時依登記的公式換算，見 R3〈判定規則〉。
2. overlap、hybrid、lead 的區間：用規格的 s 區間（假設 K 全部實現），還是 R3 的上下界（允許 `bg` 沒有及時送到）。
3. 工作站 R3 配置要不要列為 held-out（規格的 open item 2）。這決定 R3 的登記流程能不能成立。
4. header 規則：等 #4 的 C 驗證。
5. 改名：Storage 值、`k_i` 與 events、`c_miss` 與 `L_miss`、lead 的 L 與 `L_miss`。這些只是改名，等上面幾項定案後一起改。
