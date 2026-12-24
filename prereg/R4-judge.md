# R4-judge：判定程式的實作細節（登記 R4 與 R4-amend1 沒有規定的部分）

> 登記於 2026-12-24，branch `r4-costmodel`。寫成與登記時，沒有任何 R2 或 R3 的資料複製回工作站，也沒有任何 held-out 的實測值被讀過。登記後不再修改；要改就另立新檔並寫明理由。
> 補充 `prereg/R4.md`（`9bff338`）與 `prereg/R4-amend1.md`（`a4ab08f`），兩者都不修改。第 1 至 4、6 項登記兩份沒有規定的實作細節；第 5 項處理 R4 內部兩處對不上的條文（見該項）。其餘照 R4 與 R4-amend1。
> 判定程式：`model/judge_heldout.py`；轉接程式：`model/judge_adapters.py`（r4-costmodel `b723a96`）。

## 為什麼要登記

判定程式與轉接程式在合成資料上寫完、測完之後，有幾處做法是 R4 與 R4-amend1 都沒有規定的，由實作選定。這些做法會影響判定的結果，所以在任何 held-out 資料出現之前先登記，之後不再改。

## 登記的六件事

### 1. bootstrap 的亂數種子

- 實測 dT 與實測 t_deliver 的 95% CI，照 R4〈判定規則〉用 percentile bootstrap，以 seed 為單位重抽 10,000 次。
- 亂數產生器是 Python 的 `random.Random(20261223)`。所有量共用同一組重抽（同一組 10,000 個 seed 索引序列），CI 的兩端取排序後第 250 與第 9,750 個值（0 起算），與 `tools/stats_uncertainty.py` 的作法相同。10 個 seed 的值全部相同時，CI 是那個值本身（寬度 0）。
- 種子 20261223 在判定前不改。

### 2. Lambda 實測 dT 在 seed 內的聚合

R4〈判定規則〉已經規定（`prereg/R4.md` 第 122 行）：「每一對的 d = T_baseline − T_P……先在同一個 seed 內**平均** rep，再對 10 個 seed 等權平均」。R4-amend1 的〈不變的部分〉也列了「實測 dT 的定義」。本項照 R4：

- 每一對 d = T_baseline − T_P；同一個 seed 內，對 rep 取**平均**；再對 10 個 seed 等權平均。
- 已登記的 `prereg/R2a.md`（r2-lambda，第 117 行與第 244 行）在 instance 內取 3 個 rep 的**中位數**，工作站在 R4 裡也取 rep 的中位數，兩者與 R4 的 Lambda 規定不同。2026-12-24 決定維持 R4 的平均，不另立修訂。R4 的判定用平均，R2a 自己的判定照 R2a 用中位數，兩者各自報告。

### 3. 實測 t_deliver 在 seed 內的聚合

- R4〈判定規則〉第 4 項只規定 t_deliver 的判定「方法同第 2 項」（點落在 CI 內、區間與 CI 重疊），沒有規定 rep 在 seed 內怎麼聚合。
- 本檔規定：每一筆的實測 t_deliver，在同一個 seed 內取有效 rep 的**中位數**，再對 10 個 seed 等權平均；CI 照第 1 項。
- 只描述、不判定的量（第 4 項的實際 lead、第 5 項 hybrid 的兩部分、第 6 項工作站的 t_deliver）用同樣的方法算平均與 CI。
- 有任何一個 seed 沒有有效 rep 時，該筆記為「無實測」，不補值（與 dT 相同）。

### 4. Lambda 的 lead arm：每個 L 各自成為一筆，不合併

- R2 的 lead arm 以 L 的毫秒值命名（`lead_grid.json`，r2-lambda `5bf0ec0`，由預測 `17927e6` 依規則 B 算出）；預測以 t_deliver 的倍數 x 命名（`lead@x*t_deliver`，x ∈ {0, 0.5, 1, 2}）。轉接程式把每個 L 對到唯一的（x, 端點）：預測 t_deliver 區間 [lo, hi] 的某一端 e 與某個 x ∈ {0.5, 1, 2} 使 round(x · e, 3) = L；L = 0 是 x = 0。兩端都拿來比對，對不到或對到不只一個時拒絕判定，不猜。
- R4 第 122 行寫明「模型的預測不依 L 改變，所以每個 L 的 record 都直接比」，沒有規定規則 B 兩端都用、同一個 x 有兩個 L 時怎麼辦。本項規定：**這兩個 L 不合併**，每個 L 依它對到的（x, 端點）各自成為一筆實測紀錄（`<config_id>@lo`、`<config_id>@hi`），分別和同一筆預測比較 dT 與 t_deliver。只用 hi 的格子也標上端點（`@hi`）；x = 0 只有一個 L，不標。
- 判定的計數都以這種紀錄為單位：
  - 第 2 項（dT）與 R4-amend1 修訂 d 的「request path 的 dT 至少 90% 符合」：每個 L 算一筆。
  - 第 1 項（最佳區域）：每個 L 是格子裡的一個 request-path 項目；任一個沒有實測，格子就「不完整」。
  - 第 3 項（M\*）：每個 L 自成一條 M 序列，和同一筆預測的 crossover_M 比較。
  - 判定程式從 `lead_grid.json` 得知每筆預測應有幾個 L；應有而沒有實測的，記為無實測，不略過。
- 實際的 lead（handler 的 `lead_actual_us`）每筆並列回報（第 3 項的方法），只描述；不依實際 lead 重新分組，也不改變紀錄的對應。R4 第 122 行所說「以實際達到的提前量分析」是 R2 自己的分析，照 R2 的規定，不在本判定裡做。

### 5. hybrid 的 t_deliver 不判定

- R4 第 90 行規定 hybrid 的預測 t_deliver 是「fg 加 bg」，也就是兩部分的 hint 全部送完的時間；第 136 行規定實測量是「helper 開始送到送完的時間（……hybrid 的 bg）」，只有 bg 部分。兩者定義不同，比對沒有意義，所以 hybrid 的 t_deliver 不判定。這是本檔唯一處理 R4 已有條文的地方：R4 的兩處條文對不上，本項選擇不判定，不另造一個合成的實測量。
- 兩部分都列出，只描述：fg 部分（Lambda 的 `fg_deliver_us`，工作站的 fg 送完時間）與 bg 部分（helper 第一個 hint 到最後一個 hint），各照第 3 項算平均與 CI，與預測的 t_deliver 並列。
- 適用於 Lambda 與工作站的 hybrid。

### 6. 工作站的 t_deliver 只描述，不判定

- R4 第 4 項登記的實測量是 Lambda handler 的 `deliver_us`。工作站的送出時間要從 harness 每筆紀錄的 `dispatch_ns` 那一行讀出，R4 沒有登記，所以工作站的 t_deliver（serial、lead、hybrid）全部只描述：照第 3 項算平均與 CI，與預測並列，不判定。
- 判定第 4 項只包含 Lambda 的 serial 與 lead（serial 比 `fg_deliver_us`，lead 比 helper 的送出時間）。

## 不變的部分

- R4 與 R4-amend1 的其他規定全部照用：判定的四項（最佳區域、dT、M\*、t_deliver）、request path 與 interval only 的分法、各組標籤的條件、預測與結果目錄 commit 先後的檢查。
- 判定程式的其他解讀（2026-12-24 確認）：實測有兩個 family 平手時記「平手（實測）」，不算符合；只有 request path 的資料缺漏使標籤變成「不完整」，interval only 的缺漏另計，不影響標籤。
