# R4-calib 修訂 2：c_warm 改為「第一次碰已在 cache 的頁」

> 修訂 `prereg/R4-calib.md`（commit 6237b8a）與修訂 1（87f3534）的 A 部分。原檔不修改。寫於 2026-12-11，使用者核准。A 還沒有任何資料。

## 為什麼修訂

原本登記的 c_warm 是「冷讀之後緊接著再讀同一頁一次」。interrogate（opus）指出，一頁被 hint 之後，查詢對它的讀取是第一次碰一個已在 cache 的頁：mmap 要走一次 minor fault，pread 是新的 fd、冷的 CPU cache。這台機器上重跑 opus 的探測（200 次）：mmap 第一次碰 761 ns、緊接著重讀 20 ns；pread 第一次 431 ns、緊接著重讀 150 ns。依原本的定義，每避免一次冷讀省下的時間會系統性偏大。

## 修正

**c_warm 的定義**：每避免一次冷讀所省下的時間是 L_miss − c_warm，c_warm 是「第一次碰已在 cache 的頁」。「緊接著重讀」（`t_warm_ns`）保留為描述欄位，不進模型。

**新增兩種量**（每種 storage 都量）：

- `warm_page`：一般頁的 c_warm。隨機一頁，取法和 `lmiss` 相同（避開第 1 到 12 頁，32 頁 window 在檔內）。每個樣本重新開檔，mmap storage 也重新建立整個檔案的 mapping；reset 與冷檔檢查之後，從另一個 open file 對那一頁送 `POSIX_FADV_WILLNEED`、關檔，等到它駐留（最多 2 s）；寫一次讀取 buffer；空轉、依配置等待；然後單獨計時第一次讀取：mmap 是從 mapping 讀一個 byte（一次 minor fault），pread 是一次 4 KB `pread`。
- `warm_hdr`：header 讀的 c_warm。同樣的流程，讀進來的是第 1 頁，計時的是對第 1 頁 offset 24 的 16 byte `pread`（兩種 storage 都是同一個 `pread`）。

**對應**：`lmiss` 的省下時間用 `warm_page`；`lmiss_hdr4` 與 `lmiss_hdr1` 的省下時間都用 `warm_hdr`（避免的 header 冷讀變成 header 命中）。

**有效性**（新增兩種量適用，其餘規則照修訂 1）：

- `cold`：hint 之前整個檔案沒有駐留頁。
- `primed`：hint 之後、空轉之前，檢查範圍（`warm_page` 是 p-17 到 p+16，`warm_hdr` 是 1 到 33）內剛好只有目標頁駐留。
- `fault`：計時區段沒有 major fault。
- `minflt`：mmap 的 `warm_page` 剛好一次 minor fault，其餘（pread 的 `warm_page`、兩種 storage 的 `warm_hdr`）是 0。
- `pages`：讀取之後檢查範圍內仍然只有目標頁，整個檔案也只有 1 頁駐留。

**樣本**：每個 process 每種量每種 storage 15 個（共多 60 個，每個 process 310 個），每格 150 個樣本。共 50 個 process、15,500 個樣本、120 格。config hash `235199cd`。時間（推估，沒有量過）：每個樣本 0.32 到 0.52 秒，83 到 134 分鐘（`run_calib.py plan` 用每樣本 0.25 到 0.6 秒，印出 65 到 155 分鐘）。

**統計量**：

- c_warm：每個 (storage, CPU 配置) 的 `warm_page` 與 `warm_hdr` 有效樣本中位數，cluster bootstrap CI。精確度目標同樣是半寬 ≤ 中位數的 5%。
- 省下的時間：每種冷讀、每個 (storage, CPU 配置)，L_miss 中位數減對應 c_warm 中位數；CI 用同一組重抽的 round 同時算兩個中位數再相減，10,000 次。
- 緊接著重讀：每個冷讀格的 `t_warm_ns` 中位數，與逐樣本 `t_ns − t_warm_ns` 的中位數，只描述。

## 程式檢查（不是量測）

XFS 上 20 MB 的隨機 scratch 檔，假 helper，經 bench_lock，配置 u，2 個 round，每種量每種 storage 3 個樣本，加 `dispatch`、`cfixed` 各 1 個，共 64 個，全部有效。mmap 的 `warm_page` 每次剛好 1 次 minor fault，pread 的是 0；`warm_page` 與 `warm_hdr` 的 `primed` 與 `post_pages` 都剛好是目標頁，整個檔案 1 頁。`summarize.py` 跑完全程，印出 c_warm 與省下時間的表。資料沒有保留。

## 執行前的 interrogate（2026-12-11，A 還沒有資料）

修訂 2 的 diff（87f3534 到 0c4824f）交給 opus、fable、sonnet、haiku。以下經重跑確認並在執行前處理：

- **省下時間的點估計與 CI 用的 round 不同**（fable、opus）：點估計用兩格各自的全部 round，CI 只用兩格都有的 round；熱讀格少了幾個 round 時，CI 可能不包含點估計（合成資料：省下 154.263 µs，CI [104.133, 104.907]）。修正：省下時間的兩個中位數都只用兩格都有有效樣本的 round，表上寫明用了幾個 round 與兩格各自的 round 數；CI 用同一組 round。上述合成資料修正後是 104.362 µs，CI [104.134, 104.907]，用了 5 個 round（冷讀 10、熱讀 5）。
- **同一格 c_warm 印出不同的 CI**（fable、opus）：省下時間的表對 c_warm 重算 bootstrap，和主表不同。修正：沿用主表的 CI。
- **冷讀格沒有有效樣本時，省下時間的表少一列**（fable）：修正：每個 (冷讀種類, storage, 配置) 都印一列，沒有有效樣本時寫明。
- **排程整個重新產生**（opus）：熱讀樣本加進同一個 seeded block，所以既有各量的 seed（因此 `lmiss` 取的頁）、樣本順序與第 2 到 10 個 round 的配置順序都和修訂 1 的排程不同（12,500 個既有樣本中只有 264 個的 (量, storage, k, n, seed) 相同）。當時沒有任何資料，所以不影響量測；在此寫明，執行的排程就是 config hash `235199cd` 的排程。
- **草稿 A 本文的 c_warm 定義與樣本數是舊的**（haiku）：已更新草稿；登記檔不修改，以本修訂為準。

沒有發現問題的檢查：`calib` 在既有各量上的行為（新舊 binary 同一份樣本清單的駐留、fault 與 warmer 欄位相同）、`summarize.py` 在既有各量上的輸出（拿掉熱讀樣本時新舊逐字相同）、新兩種量的有效性規則（各種錯的 minflt、majflt、primed、pages、cold 都被剔除）、排程（15,500 個樣本、120 格、熱讀每格 150 個）。
