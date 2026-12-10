# R4-calib 修訂 1：interrogate 之後、A 執行之前的修正

> 修訂 `prereg/R4-calib.md`（commit 6237b8a）的 A 部分。原檔不修改。寫於 2026-12-11，A 還沒有執行，沒有任何 A 的資料。

## 為什麼修訂

依整合規則第 4 條，A 的量測程式（`model/microbench/calib.c`、`run_calib.py`、`summarize.py`，commit 21e0e1a）在執行前交給四位 reviewer（opus、fable、sonnet、haiku）做 interrogate。下列發現都經重跑確認，會讓 A 量到或報出和登記內容不同的東西，所以在執行前修正。

## 修正

1. **計時區段裡的 copy-on-write fault**（fable）：每個樣本的 reset 會 fork drop-caches helper，之後 calib 的讀取 buffer 變成 copy-on-write，所以每個 pread 類冷讀（pread 的 `lmiss`、兩種 header 冷讀的兩種 storage）在計時區段裡都多一次 minor fault，熱讀沒有。XFS scratch 檔上重現：這些樣本的 `minflt` 是 1 到 2。修正：reset 之後、空轉之前先寫一次 buffer。修正後同樣的檢查 `minflt` 全部是 0。新增有效性規則 `minflt`：`lmiss` 與兩種 header 冷讀的計時區段不能有 minor fault。
2. **繼承的 `WARM_*` 環境變數**（fable）：calib 執行 warmer 時只設定 `WARM_METHOD`（coalesce 另設兩個），不清掉環境裡原本的 `WARM_*`。環境裡有 `WARM_DELIVERY=coalesce` 時，perpage 的 `cfixed` 實際以 coalesce 送出（XFS scratch 檔上 166 µs 變 82 µs），樣本仍判為有效。修正：calib 在執行 warmer 前清掉所有繼承的 `WARM_*`；`run_calib.py run` 在環境有 `WARM_*` 時拒絕開始。
3. **格數**（fable、haiku）：`run_calib.py plan` 把 `cfixed` 的四個 N 算成同一格，所以印出 70 格；summarize 依 N 分格，實際是 100 格（`cfixed` 每個 (模式, N, 配置) 50 個樣本）。`prereg/R4-calib.md` 的「共 70 格」改為 **100 格**。樣本總數 12,500 與 config hash `47a0e41f` 不變。
4. **只有一個 round 的格子被判為達標**（fable、haiku）：cluster bootstrap 只重抽有有效樣本的 round，只剩一個 round 時區間寬度是 0，印出「達標」。修正：有效樣本來自少於 2 個 round 的格子，CI 印 n/a，判為不達標。
5. **檢查範圍外的頁**（fable）：`pages` 規則只看第 1 到 33 頁（header）或 p-17 到 p+16 頁（`lmiss`），範圍外多讀進的頁不會被發現。修正：`pages` 另外要求整個檔案的駐留頁數等於這種事件應讀進的頁數（mmap `lmiss` 32、pread `lmiss` 1、`lmiss_hdr4` 4、`lmiss_hdr1` 2）。
6. **讀不到頻率**（haiku）：`scaling_cur_freq` 讀不到時記為 -1，仍算有效。新增有效性規則 `freq`：三個時點的頻率都必須讀得到。
7. **不完整的資料**（fable）：summarize 對只跑了一部分的資料不會標示。修正：輸出第一行寫明 `raw.csv` 是否含有設計的全部 12,500 個樣本。

## 沒有採用的發現

- **warmer binary 沒有檢查是否比 `warmer.c` 新**（sonnet、haiku）：c_fixed 量的是 harness 實際執行的那個 warmer，它是 git 追蹤的 binary，乾淨工作樹的檢查保證它和 commit 相同，`env.txt` 記錄兩者的 sha256；git checkout 會改寫兩者的 mtime，用 mtime 判斷新舊不可靠。opus 另外確認 binary 與 `warmer.c` 最後在同一個 commit（53896b8）改動。不修改。
- **熱讀對照量的不是被 hint 的頁實際付的讀取**（opus）：見下一節，等使用者決定。

## 待使用者決定（A 在決定之前不執行）

c_warm 的定義。登記的是「冷讀之後緊接著再讀同一頁一次」。opus 指出，一頁被 hint 之後，查詢對它的讀取是「第一次碰到一個已經駐留的頁」：mmap 還要走一次 minor fault，pread 是新的 fd、冷的 CPU cache。這台機器上重跑 opus 的探測（ext4 上已在 cache 的檔案，200 次）：mmap 第一次碰 761 ns（每次一個 minor fault），緊接著重讀 20 ns；pread 第一次 431 ns，緊接著重讀 150 ns。所以依登記的定義，「省下的時間」L_miss − c_warm 每次會偏大約 0.3 µs（pread）到 0.7 µs（mmap）。
