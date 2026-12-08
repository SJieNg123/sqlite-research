# headline 改寫：何時該在 request path 上 prefetch

2026-12-09，branch `r3-overlap`。登記草稿是 `prereg/drafts/R3.md`。這份說明不含任何新的量測。

## 要您決定的事

目前的 headline 是「把 prefetch 成本算進來，first-query 排名就反轉」。模擬審稿 4/4 認為這個反轉是成本模型造成的：prefetch 與 query 串行，而且只算第一個 query。我建議把 headline 改成一條決策規則，圖改成累積 latency 對 query 數 M 的交換點圖。

**請在 final batch 開跑之前決定。** 交換點圖不論 M* 落在哪裡都能畫，所以現在決定框架不受結果影響。看到資料再挑 headline，正是護欄要防的分岔路徑。

## 決策規則

設 D(P) 是在 request path 上送出頁集合 P 的時間，k_i(P) 是第 i 個 query 在 P 已駐留時的冷讀次數，c_miss 是一次冷讀的成本。在 request path 上送 P，比什麼都不送划算，若且唯若

  D(P) < c_miss · Σ_{i≤M} (k_i(∅) − k_i(P))

右邊隨 M 增加，左邊不變，所以每一對策略都有一個交換點 M*。規則因此分成三步：

1. **hint 能在 request 之前送完**（init 期間，提前量 L 大於送出時間）：送 bulk 集合，request path 上不付 D。
2. **只能在 request 裡送**：預期 query 數 M ≥ M*(bulk, precise) 時送 bulk（用 chunked），否則送精確集合（`Skel`）。
3. **送 hint 本身就要付儲存的讀取成本**（Lambda 的 squashfs，依 R2a 的 H-sync）：D 不再便宜，M* 往大移，甚至不存在。

讀者帶走的是 M*，以及它怎麼隨 D、c_miss 與儲存的讀取粒度變化。目前的 first-query 結果是 M = 1 的特例。

## 怎麼驗證

規則的每一項都由同一個模型預測，並在兩個平台上各自檢驗。依您 2026-12-09 的指示，這個模型之後併進 #4 的 `model/costmodel.py`，論文只有一套預測。

- **工作站（R3）**：預測各對的 M*，harness（mmap，32 頁 read-around）與 SQLite 預設（pread，實測無 read-around）兩種設定各算一次。final batch 量出實際的 M*。overlap、hybrid 與 init-L 的 M* 模型無法預測，只登記判定規則，由資料回答規則第 1 步在工作站上是否成立。helper thread 的兩種 CPU 配置（獨立核心；同一核心加 7% 配額）界定重疊效果在 Lambda 128 MB 上剩多少。
- **Lambda（R2a 加 M 軸）**：R2a 已登記 M = 1 的方向，A、B 上每個策略都增加 e2e，理由是規則第 3 步。Lambda batch 加入 M ∈ {1, 10, 100}，檢驗在 squashfs 上 M* 是否落在 100 以內，以及 init mode 是否把成本移出 request。
- **規則成立的條件**：兩個平台上，登記的預測與實測類別大多相符。不符的格子照實回報，由您決定論文怎麼寫。

## 設計依據（推算，不是量測，論文不會用）

用 unified_v7 的 `avg_us` 與 `deliver_us` 推算整條 100,000 次讀的 trace：A 上 baseline 與 `Skel` 約 214 ms，`Dump` per-page 約 164 ms、chunked 約 160 ms。B 的模式相同（220 對 169、165 ms），C 的差距很小（160 對 155、154 ms）。這只說明交換點存在於 M = 1 與 M = 100,000 之間，所以 R3 登記的是交換點的位置，不是「會不會交換」。論文的數字只來自 final batch。

模型對串行 chunked `Dump` 與 baseline 交換點的預測（中位數）：A 約第 6 個 query，B 約第 4 個，C 在第 1 個就已經比較快。overlap 的交換點無法預測。

## 若採用，論文要改的地方

- Figure 2 改成交換點圖（規格已固定在 R3.md〈圖〉）。
- 貢獻第一點改寫成決策規則與 M*。
- §2.3 的式 1、2 加上 M 與 L，first-query 的結果保留為 M = 1 的特例。
- §2.4 的 reference mode 改用 chunked。per-page 只作為較弱的形式畫成虛線，回應審稿意見對 4,400 次 syscall 的批評。

## 若不採用

保留 first-query headline，交換點圖放在 §5 作為延伸。這樣做，審稿人「反轉是設計出來的」這個論點在 headline 上仍然成立。
