# R4 修訂 1：規格第十八版的 L_miss、request path 上的最佳區域、閒置配置的 header 區間

> **登記版本**（2026-12-20），branch `r4-predictions`。修訂 `prereg/R4.md`（`9bff338`），原檔不修改。本檔先 commit，之後才重新產生並 commit `predictions/heldout.json`。
> 本檔沒寫到的部分，一律照 `prereg/R4.md`。

## 為什麼修訂：舊的預測在任何 held-out 資料出現之前就被取代

`9bff338`（`prereg/R4.md`）與 `fdf8442`（`predictions/heldout.json`，3,528 筆）都保留，不修改。但從本檔起，兩者不再用來判定。被取代時，Lambda 的計時 batch 與工作站的 final batch 都還沒有跑，所以沒有任何 held-out 資料出現過。取代的原因有兩個。

**1. 輸入過時。** 那兩個 commit 依據的版本都已經更新：

| 輸入 | 舊版本 | 現行版本 |
|---|---|---|
| 規格 | 第十六版 `0dafea5` | 第十八版 `d99daa5` |
| L_miss 的輸入 | `notes/lambda-lmiss-input.md` 的 `2d3300a` | `ad4c7f3` |
| 模型 | `0713f04` | `0d997ad`（閒置配置的 header 改用修訂 9 的結果，在 `ba1035b`） |
| R3 設定 | `config/r3_dispatch.json` 的 `88bdb5c` | `cc622e8`（加入 u_w200 與 `lead_checked`，設定檔 hash `74e8a77ed1bb`） |

舊預測因此有三處與現行輸入不一致：

- 256 MB 與 /tmp 的 L_miss 被當成「沒有提供」，共 750 筆 dT 是 null。第十八版 §5 改成在區間內預測。
- 閒置配置有 882 筆缺少 L_hdr,1。修訂 9 補上了這個值。
- squashfs 128 MB 的每一次冷 block 都用同一個 L_miss 區間 [0.9, 19] ms。第十八版 §5 改成每個 invocation 的第一次用 L_first，之後用 L_later。

**2. 判定規則判不出區域。** R4 把 overlap、hybrid、lead 與 serial 的 plan 放在同一格比較最佳區域。前三者的 s 區間包含 s = 0，也就是 prefetch 完全不花成本，所以它們的上界幾乎總是大於 0。結果：

- Lambda 的 72 格一格都判不出來；
- 全部 240 格只判出 19 格。

貢獻第一點的決策規則（Decisions 第 1 項）問的，本來就是要不要在 request path 上 prefetch。

**揭露。** 這個問題是看了 `fdf8442` 的預測值才發現的。預測值是模型的輸出，不是資料；本修訂寫成時，仍然沒有任何 held-out 資料出現過。

## 修訂 a：最佳區域只比 request path 上的 plan

- **參與比較的 plan**，以下稱「request path 的 plan」：
  - no-prefetch，dT 恆為 0；
  - serial per-page：`Skel`、`Skel+10`、`Dump`，Lambda 另有 `Dump-N`；
  - serial chunked：`Dump`。
- **family 不變**：small set 是 `Skel`、`Skel+10`、`Dump-N`；bulk 是 `Dump`。
- **一格的判法**照 R4〈最佳區域〉的區間支配規則，只是候選換成上面這些 plan。
- **只回報、不比區域的 plan**：overlap（lead@0）、lead@L（L > 0）與 hybrid。
  - 照樣給 `dT_interval`（s = 0 與 s = 1 兩端）與 t_deliver。
  - 不參與最佳區域，也不判定 M\*。這些 record 的 `crossover_M` 是 null。
  - 它們只判定一件事：實測 dT 的 CI 是否與預測區間重疊。
  - 每筆 record 的 `role` 欄寫明屬於哪一種：`request path` 或 `interval only`。
- **M\*** 只對 request path 的 plan 計算，定義照 R4。

## 修訂 b：Lambda 的 L_miss 依規格第十八版 §5

### squashfs（每次冷讀事件是一個 block）

| 記憶體 | L_first（每個 invocation 的第一次冷 block 事件） | L_later（之後每一次） |
|---|---|---|
| 128 MB | 900 µs | 19,000 µs |
| 256 MB | 900 µs | 區間 [900, 19,000] µs |

- **256 MB 的假設**：L_later 不會比 128 MB 的慢，也不會比 L_first 快，所以落在兩個已發表值之間。根據是「CPU 多一倍，不會讓解壓變慢」。這是規格第十八版 §5 寫明的假設，不是量測。
- **計數**：invocation 內每一次冷 block 事件，不論由 hint 還是由 query 引起，按時間順序計數，第一次用 L_first，其餘用 L_later。
  - init 期間開 handle 讀進 block 0，不在 invocation 裡，不計入。
  - 一個 request 的前 M 個 query 都在同一個 invocation 裡，所以 M > 1 時仍然只有一次 L_first。
  - baseline 的第一次事件是第一個 query 的第一次冷 block。
- **哪一次算「第一次」**（解讀）：
  - serial 的 plan：送出在 query 之前，所以送出時有同步解壓的 block（U_sync ≥ 1）時，第一次就是送出的第一個 block；沒有的話，是 query 的第一次冷 block。
  - overlap、lead、hybrid：helper 與 query（hybrid 還有 fg）的先後不確定，lead@L > 0 的 helper 甚至可能在 init 期間送。所以每一種可能的歸屬都算一次，區間取聯集。可能的歸屬是：任何一個有同步解壓 block 的部分，或 query。
  - hybrid 的 fg 與 bg 共用的 block，照 `fdf8442` 的作法，兩種送出順序都算，取聯集。
- **dT 的寫法**：照規格 §2，dT 仍然寫成係數乘參數的和，只是 squashfs 的 L_miss 拆成 L_first 與 L_later 兩個參數。
  - 兩個參數的係數，是 baseline 減掉 plan 在各自位置上的事件數；送出的事件再乘上 s。
  - 區間的兩端照 `predict_lambda` 的作法：每個參數依係數的正負取它的一端。
  - 同一個 L_first 或 L_later 在 baseline 與 plan 之間共用，會互相抵消。

### /tmp（ext4）

- 已發表的 probe 讀的是 squashfs，所以 /tmp 沒有 L_miss。依規格第十八版 §5，/tmp 每一次冷讀事件（page、hdr4、hdr1）的 L_miss 都是區間 [69.320, 19,000] µs。
  - 下界是工作站在配置 u 的 pread L_miss（校準 A 的 `lmiss`、`pread`、`u`）；上界是 128 MB 的 L_later。
  - 這個範圍是假設，不是量測。
- /tmp 不分 L_first 與 L_later；三種事件各自是一個參數，都在同一個範圍內。
- 規格寫的是「pread L_miss」，所以下界照字面取 page 事件的值，三種事件都用它，也不依讀取路徑改變（`harness` 在 /tmp 上走 mmap）。這比按事件種類各取一個值更寬。

### 只登記分類在整個區間內不變的格子

256 MB squashfs 與 /tmp 的每一格，只有在 L 的整個範圍內分類都不變時，才登記最佳區域；否則記為「undetermined (model)」。

- R4 的區間支配規則就是在檢查這件事：每個 plan 的區間，已經涵蓋了 L 範圍裡的所有值（加上 c_warm、c_dispatch、c_fixed 的區間），所以判得出的格子，在整個範圍內分類都相同。
- 這個判法忽略了同一格各 plan 共用參數造成的相關，所以偏保守，和 R4 一樣。
- dT 本身照常給區間，照常判定重疊與否。

### t_deliver

t_deliver = c_fixed + Σ c_dispatch(k) + 送出時同步解壓的 block 的 L。

- serial 的 plan：送出的第一個 block 用 L_first，其餘用 L_later。
- overlap、lead、hybrid：再加上「送出的 block 全用 L_later」這種歸屬，兩者取聯集。
- 256 MB 的上界用 L_later 的上界（19,000 µs），所以現在有完整的區間。
- /tmp 沒有同步解壓，t_deliver 與 L_miss 無關。

## 修訂 c：閒置配置的 header 區間用修訂 9 的兩種結果

- **適用的配置**：u_w200、b100、b14。
- **兩端怎麼算**：hdr1 事件的兩端，用修訂 9 在同一個 (storage, 配置) 的兩種結果：「只讀第 1 頁」用 `lmiss_hdr1_p1` 的中位數，「讀第 1 到 4 頁」用 `lmiss_hdr1_p4` 的中位數。c_warm 仍是 `warm_hdr`。
- **實作**：這是 `0d997ad` 的 `predict_dT`（`HDR1_SLEEP_ENDS`），工作站的校準用 `load_workstation_calibration()`（校準 A 加修訂 9）。
- **涵蓋情況**：6 個 (storage, 配置) 兩種結果都有值。
- **「other」結果**：照修訂 9 的規定不計成本。實測若有這類事件，它的成本不在預測區間的定義之內；論文照實寫明。
- **配置 a**：維持校準 u 的 `lmiss_hdr1`，給點預測。

## 修訂 d：判定規則

- 主要規則維持 R4 的寫法，與規格 §7.1 一致。
  - 區間預測：實測 dT 的 95% CI 與預測區間有重疊，記為「符合」。
  - 點預測：點落在實測 CI 內，記為「符合」。
- 較嚴的一級另外回報：實測 CI 完全落在預測區間內。
- 最佳區域與 M\* 的判定照 R4，只是範圍換成修訂 a 的 request path plan。

**各組的標籤**（只是標籤，不是檢定）：

- 一組「成立」需要兩個條件：
  - 每個預測區域判得出的格子都「符合」；
  - request path 的 plan 中，dT 有預測的 record 至少 90% 符合。
- overlap、hybrid、lead 的符合率另外回報，不進這個標籤。

## 各組失敗時論文的寫法：補充與修改

R4 的寫法照用，以下修改或補充。

- **T1-sq128**：L_miss 改成每個 invocation 的 L_first 與 L_later，論文照此描述這個平台輸入的用法。
- **T1-sq256**（取代 R4 的寫法）：
  - 預測建立在「256 MB 的 L_later 落在 [L_first, 128 MB 的 L_later] 之間」這個假設上，論文寫明。
  - 登記了區域的格子，照 T1-sq128 的方式判定與書寫。
  - 這組的區域或 dT 不符時，論文除了 T1-sq128 的寫法，還要寫明：可能是這個假設不成立。這個可能性不另做檢驗，也不事後改範圍。
- **T1-tmp**（取代 R4 的寫法）：
  - dT 與區域都有預測，論文寫明它建立在「/tmp 的 L_miss 落在 [工作站 pread 在 u 的值, 128 MB 的 L_later] 之間」這個假設上，不是量測。
  - 符合時，論文說 R2b 在這個假設範圍內符合預測，不說模型量出了 /tmp 的 L_miss。
  - 不符時，寫法同 T1-sq256，原因候選換成 /tmp 的範圍假設。
  - t_deliver 的寫法照 R4。
- **overlap、hybrid、lead（各組都有）**：實測 CI 與 s ∈ [0, 1] 的區間不重疊時，代表重疊的效果超出了兩個極端：比 serial 更差，或比完全不花成本更好。論文逐筆報出，寫明模型的 s 區間沒有涵蓋這些情況，把 helper 與 query 的競爭列為待查的機制，不擬合 s。
- **T2-sleep**：R4 提到「很多 record 缺少閒置後的 L_hdr,1」，這一點不再適用。實測若常見 other 結果，論文照修訂 c 寫明。

## 不變的部分

- held-out 清單：Lambda 1,008 筆，工作站 2,520 筆，合計 3,528 筆。
  - Lambda 的 plan 與 R2a、R2b 草稿（`abbbe00`）相同。
  - 工作站的 arm、CPU 配置與 M 網格與 R3 草稿（`01774f3`）及 `config/r3_dispatch.json`（`cc622e8`，hash `74e8a77ed1bb`）相同。
  - `lead_checked` 只影響 R3 怎麼判定 run 有效，不影響預測。
- 以下照 R4 不變：
  - 聚合：10 個 seed 的平均；
  - 實測 dT 的定義；
  - c_init；
  - hybrid 的組合：fg 的 s = 1，bg 的 s ∈ [0, 1]，c_fixed 兩部分各算一次；
  - 配置 a 用校準 u；
  - Lambda 的 c_warm、c_dispatch、c_fixed 取 u、b100、b14 的最小值與最大值；
  - 隔離聲明。
- 本修訂的 session 依然沒有讀 paper repo、`results/lambda/`、任何計時結果。這次 merge 帶進了工作站 2026-12-11 的舊設定重跑結果目錄與 fsdiag 的目錄，都沒有打開。

## 完成條件（依護欄第 2 條，不寫結果方向）

- 由 `model/heldout.py` 依 R4 與本修訂重新產生 `predictions/heldout.json` 與 `predictions/summary.txt`，在本檔之後 commit。commit 訊息列出每個輸入檔的 commit。
- 3,528 筆都寫出來；null 的寫明原因。
- held-out 資料進來之後，依 R4 與本修訂的判定規則逐格、逐筆記錄，連同 null 與「不符」一起交給 PI。
