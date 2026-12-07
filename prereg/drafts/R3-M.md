> **DRAFT. 不算登記。** 這份草稿放在 `prereg/drafts/`，可以修改。登記時另存為 `prereg/R3-M.md` 並 commit，之後不再修改。

# R3-M：一個 request 跑 M 個 query 時，各策略與 dispatch mode 的累積 latency

> 起草：2026-12-07，branch `r3-overlap`（自 `r2-lambda` 147a34a 分出）。DB `pipeline/preparation/layout_rewriter/runs/test.db`（sha256 `2504a6b1…`）。
> 登記前的前提：(1) 標「待 PI 定」的項目都已決定；(2) 與 #3 session 對齊 dispatch plan 的資料形狀與 helper thread 的實作（見〈與 #3 的關係〉）；(3) 量測路徑的 diff 過了護欄第 4 條（interrogate、blast-radius、舊設定小規模重跑落在原 CI 內）。

## 要回答的問題（只有這一個）

工作站上，冷啟動後的一個 request 依序執行 trace 的前 M 個 query（M = 1 到 100）。從 request 開始到第 M 個 query 完成的 wall-clock 時間，在下列 dispatch mode 之間如何排序？各對策略的排序在哪個 M 交換？

## 為什麼要問（審稿意見，4/4 共識）

目前的 headline（Figure 2、貢獻第一點）是「把 prefetch 成本算進來，first-query 排名就反轉」。審稿人指出這個反轉是成本模型設計出來的：

- e2e = t_deliver + t_fq（main.tex 式 1 與 2）。所有 hint 送完，query 才開始。
- per-page 的 `Dump` 是 4,400 次 syscall，卻被當成 reference mode（main.tex §2.4）。
- workload 有 100,000 次讀，結果只看第一個 query。

審稿人認為「前景送 4,400 次 fadvise 比 3 到 4 次 fault 慢」用紙筆就能算出，不像 finding。真實 request 會跑 M 個 query，大 set 的成本可以攤提；prefetch 也可以和 query 重疊。兩點都可能讓排名翻回去。

## 登記前已知的事（揭露，不是本實驗的資料）

依 unified_v7（同一個 batch，已發表於 `results/unified_v7`）的 `avg_us` 與 `deliver_us`，跑完整條 100,000 次讀的 trace，串行 `Dump` 已經比 baseline 快：

| workload | baseline | `Skel` per-page | `Dump` per-page | `Dump` chunked |
|---|---|---|---|---|
| A | 214 ms | 214 ms | 164 ms | 160 ms |
| B | 220 ms | 220 ms | 169 ms | 165 ms |
| C | 160 ms | 160 ms | 155 ms | 154 ms |

（10 個 seed 的中位數，總時間 = 中位 `deliver_us` + 中位 `avg_us` × 100,000。）A、B 的差距約 50 ms，與 baseline 整條 trace 的約 180 次 major fault、每次約 260 µs 相符。所以 M = 1 的反轉在 M = 100,000 時已經不成立。本實驗問的是兩者之間的交換點，以及 overlap 會不會讓它消失。這個事實在設計時已知，預測與判定規則因此寫成交換點的位置，而不是「會不會交換」。

## 資料形狀：dispatch plan

每個 arm 是一個 dispatch plan，不是一個新 strategy：

| 欄位 | 意義 |
|---|---|
| `fg` | request 開始後、第一個 query 之前，由 request thread 送出的頁集合 |
| `fg_hint` | `perpage`（每頁一次 `POSIX_FADV_WILLNEED`）或 `chunked`（連續區段，每次至多 W = 32 頁） |
| `bg` | 由 helper thread 送出的頁集合 |
| `bg_hint` | 同上，本實驗固定為 `chunked` |
| `bg_lead_us` | helper 相對於 request 開始的提前量 L。本實驗固定 L = 0；#3 的 init-overlap lead-time sweep 是同一欄位的 L > 0 |

本實驗的 arm（workload A、B、C 各自的 unified_v7 凍結頁集合）：

| arm | `fg` | `fg_hint` | `bg` |
|---|---|---|---|
| baseline | ∅ | | ∅ |
| `Skel` serial-perpage | `Skel` | perpage | ∅ |
| `Skel+10` serial-perpage | `Skel+10` | perpage | ∅ |
| `Dump` serial-perpage | `Dump` | perpage | ∅ |
| `Dump` serial-chunked | `Dump` | chunked | ∅ |
| `Dump` overlap | ∅ | | `Dump` |
| `Dump` hybrid | `Skel` | perpage | `Dump` − `Skel` |

io_uring 的一次 batch 不設 arm。helper thread 與 #3 在 init 期間送 hint 的 mode 是同一個機制，也能移植到 R2 的 Lambda handler。一個機制就足以檢驗審稿人的論點。這是事先宣告的省略，論文要寫明。`Dump-N` 不設 arm，它是 `Skel+10` 的 matched-budget 對照，與本問題無關。

## state 與計時

- state 與 unified_v7 相同：handle 在 reset 之前開好，reset 後 page cache 裡沒有資料庫頁。
- **所有 arm 都在同一個 process 內量**，包括串行 arm。現行的 e2e 是 warmer process 自計的 `deliver_us` 加上 harness 量的 `fq`，兩段拼起來。overlap 無法這樣拼，所以 R3-M 的所有 arm 都改用同一個時鐘。
- t0 = request 開始，即送出 `fg` 第一個 hint 之前（baseline 與 overlap 則是第一個 query 之前）。helper thread 在 init 時建立並 pin 在固定 CPU（**待 PI 定**：建議 query 在 CPU 8、helper 在 CPU 9，同屬 `bench_lock.sh` 的 CCD1），在 condition variable 上等。t0 時 request thread 喚醒它，喚醒成本算在 request 裡。
- 每個 query 記錄完成時刻 t_end[i]。累積 latency cum(M) = t_end[M] − t0，包含 query 之間 harness 的固定開銷，每個 arm 都一樣。
- helper 送完 `bg` 的時刻 `bg_done_us` 與 request 結束時 `bg` 的 mincore 駐留比例只作機制檢查，不判定。

## 指標

**主要指標**：對每一對 (arm, ref) 與網格上的每個 M ∈ {1, 2, 5, 10, 20, 50, 100}，R(M) = cum_arm(M) / cum_ref(M) − 1。每個 seed 先取 rep 的中位數，再算 R，對 10 個 seed 等權平均。95% CI 用 percentile bootstrap，以 seed 為單位（n = 10）重抽 10,000 次。

登記的 ref 只有兩個：baseline，以及 `Skel` serial-perpage（論文目前推薦的精確集合）。

**交換點**：M*(arm, ref) 是網格上最小的 M，使該 M 以及所有更大的網格點都判為「降低」。網格上沒有這樣的點時記為「> 100」。

**次要指標（只描述，不判定）**：1 到 100 每個 M 的點估計曲線與其交點；`bg_done_us`；`bg` 駐留比例；每個 query 的 `majflt`。

## 預測（先於資料寫下）

**預測就是 `prereg/design/r3_cumulative_model.py` 的輸出**（`prereg/design/r3_cumulative_model.out`，〈registered classes〉表），不另作文字判斷。模型只用 DB bytes、trace、unified_v7 凍結頁集合與 unified_v7 的計時：

- 每個 query 走 items B-tree 的路徑，加上 page 1。一次 miss 讓以該頁為中心的 32 頁 mmap read-around window 駐留。
- 校準一：整條 100,000 次讀的 major fault 數，read-around 模型預測 A 202、B 202、C 21，unified_v7 量到 186、188、19。只算單頁的模型預測 3,326、3,327、337，偏差約 18 倍，因此只留在校準表。這個取捨在印出任何 class 之前、只看校準表就做了。
- 校準二：各頁集合的 first-query latency，模型與實測的中位相對誤差 `Dump` 0.00，A、B 的 `Skel`、`Skel+10` 0.16 到 0.19，C 的 `Skel` 0.24、`Skel+10` 0.97。已知的殘差：模型每次 miss 用同一個成本，但 window 多半已駐留的 miss 讀得較少，所以 C 上只剩一次晚 miss 的集合被高估。
- 串行 arm 照式子算。overlap 與 hybrid 只能給上下界（下界：`bg` 在 t0 已全部駐留；上界：`bg` 完全沒幫上忙）。兩端分類不同的格子記為「undetermined (model)」，不登記預測。

模型的主要預測（交換點為 10 個 seed 的 min/中位/max）：

| workload | arm vs ref | 預測交換點 |
|---|---|---|
| A | `Dump` serial-chunked vs baseline | 5 / 6 / 8 |
| A | `Dump` serial-perpage vs baseline | 20 / 25 / 34 |
| A | `Dump` serial-chunked vs `Skel` | 7 / 9 / 14 |
| B | `Dump` serial-chunked vs baseline | 4 / 4 / 8 |
| B | `Dump` serial-perpage vs baseline | 15 / 20 / 33 |
| B | `Dump` serial-chunked vs `Skel` | 7 / 8 / 11 |
| C | `Dump` serial-chunked vs baseline | 1（M = 1 已降低） |

overlap 與 hybrid 的格子全部是「undetermined (model)」。模型無法預測 helper thread 與 query 的競爭，這正是要量的部分。

## 樣本、執行與有效性

- workload A、B、C，seed 1 到 10，每個 arm 10 rep 加 1 個丟棄的 warmup（與 unified_v7 的 async arm 相同）。
- pragma 依 PI 決定 A 兩者都報：`harness`（`cache_size=0`、`mmap_size` = 檔案大小）與 `sqlite_default`。預測只對 `harness` 登記。`sqlite_default` 不走 mmap，模型的 read-around 假設不適用，只依判定規則分類、不預測。
- 依 CLAUDE.md，這些 arm 屬於 final batch，與 Decision A 的 baseline、#3 的 dispatch mode、lead-time sweep 與各策略在同一個 build、同一個 batch 輪流跑。本檔不單獨開 batch。
- 每次執行經 `scripts/bench_lock.sh`。執行期間本機不 build、不開 subagent。這台機器也有其他使用者的工作（2026-12-07 看到另一位使用者的長時間 build），開跑前記錄 `uptime` 與 load，沿用 v7 的 `load` 欄位。
- 有效性（不過就作廢該 run，回報作廢率）：reset 後 `cold_pct` = 0；oracle 檢查前 M 個 query 的結果；`fg` 的 hint 數等於計畫頁數；overlap 與 hybrid 的 helper 在 request 結束前確實已被喚醒（`bg_start_us` 有值）。
- 量測路徑的變更（harness 內的 dispatch plan、per-query t_end、helper thread）依護欄第 4 條把關。另加一項舊設定檢查：串行 arm 在 M = 1 的 cum(1) 與 unified_v7 同一格的 `e2e_warm_us` 比較，記錄差值。in-process 少了 warmer 的 process 邊界，所以差值不必為零，但要能解釋。

## 判定規則

每個 (workload, pragma, arm, ref, M) 分開判定，margin 用 R2a 與論文 portability 圖相同的 |R| < 0.10。

| 結果 | 條件 |
|---|---|
| **降低** | CI 上界 < −0.10 |
| **增加** | CI 下界 > +0.10 |
| **等價** | CI 完全落在 (−0.10, +0.10) |
| **未定** | 其他情況。照實回報，不追加 run，由 PI 決定 |

登記預測的格子，實測類別與預測相同記為「符合」，不同記為「不符」，未定記為「未定」，三者都回報。

## 圖（事先固定，避免事後挑選）

新的 headline 圖：x 軸 M（1 到 100，對數刻度），y 軸 cum(M)（中位數，陰影為 seed bootstrap 95% CI），每個 workload 一個 panel，`harness` pragma。曲線：baseline、`Skel` serial-perpage、`Dump` serial-chunked（實線，bulk 的較強形式）、`Dump` serial-perpage（虛線）、`Dump` overlap、`Dump` hybrid。每個登記的交換點 M* 標成垂直刻度；M* > 100 的寫在 panel 角落。`Skel+10` 與 `sqlite_default` 放在附錄的同款圖。

## 兩種結果各自對論文的影響

- **串行交換點落在小 M（例如個位數到數十），overlap 或 hybrid 在 M = 1 就不增加**：「precise set 勝過 bulk」只在 request 很短、而且 prefetch 必須串行時成立。headline 改成交換點圖，貢獻第一點改寫成「何時 bulk 會贏」。這會取代論文目前的主結論，依護欄第 5 條，改寫範圍由 PI 決定。
- **overlap 在小 M 增加（helper 與 query 競爭），交換點落在可觀的 M**：串行反轉之外，還有一個 overlap 也付不掉的區間。headline 同樣改成交換點圖，但結論是「短 request 用精確集合，長 request 用 overlap 的 bulk」。
- **未定或與預測大量不符**：照實寫出 CI，由 PI 決定。不調參數讓結果翻轉。

## 不在範圍內

- Lambda：128 MB 的 Lambda 只分到一小部分 vCPU，helper thread 不是免費的，工作站的 overlap 結果是上界。R2 的 Lambda batch 已排入 #3 的 helper-thread mode；M 軸要不要也移植過去，**待 PI 定**。
- external-warmer 邊界（式 2）：open 成本對所有 arm 相同，不改變交換點的排序，只平移曲線，本檔不判定。

## 待 PI 定

1. headline 與貢獻第一點是否改寫成交換點圖（依護欄第 5 條）。
2. 本檔是併入 #3 的 prereg，還是單獨登記。兩者共用 dispatch plan 與 helper thread，建議由 #3 session 實作 harness 變更，本檔只加 M 軸與 overlap、hybrid 三個 plan。
3. helper thread 的 CPU 配置（建議 8 與 9）。
4. M 軸是否移植到 R2 的 Lambda batch。

## 完成條件（依護欄第 2 條：不寫結果方向）

- final batch 中本檔登記的所有 run 都跑完，或作廢並記錄原因。
- 每一格依登記規則判定並記錄，與預測逐格對照。
- 結果與判定交給 PI。
