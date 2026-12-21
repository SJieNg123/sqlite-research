# R4-calib 修訂 4：修訂 2 執行前的 interrogate

> 修訂 `prereg/R4-calib-amend2.md`（commit 0c4824f）。修訂 2 原檔不修改（fcb7448 曾把下面這段直接接在修訂 2 後面，違反「已 commit 的 prereg 檔不修改」，已還原並改寫成本檔）。寫於 2026-12-11，A 還沒有任何資料。

修訂 2 的 diff（87f3534 到 0c4824f）交給 opus、fable、sonnet、haiku。以下經重跑確認並在執行前處理：

- **省下時間的點估計與 CI 用的 round 不同**（fable、opus）：點估計用兩格各自的全部 round，CI 只用兩格都有的 round；熱讀格少了幾個 round 時，CI 可能不包含點估計（合成資料：省下 154.263 µs，CI [104.133, 104.907]）。修正：省下時間的兩個中位數都只用兩格都有有效樣本的 round，表上寫明用了幾個 round 與兩格各自的 round 數；CI 用同一組 round。上述合成資料修正後是 104.362 µs，CI [104.134, 104.907]，用了 5 個 round（冷讀 10、熱讀 5）。
- **同一格 c_warm 印出不同的 CI**（fable、opus）：省下時間的表對 c_warm 重算 bootstrap，和主表不同。修正：沿用主表的 CI。
- **冷讀格沒有有效樣本時，省下時間的表少一列**（fable）：修正：每個 (冷讀種類, storage, 配置) 都印一列，沒有有效樣本時寫明。
- **排程整個重新產生**（opus）：熱讀樣本加進同一個 seeded block，所以既有各量的 seed（因此 `lmiss` 取的頁）、樣本順序與第 2 到 10 個 round 的配置順序都和修訂 1 的排程不同（12,500 個既有樣本中只有 264 個的 (量, storage, k, n, seed) 相同）。當時沒有任何資料，所以不影響量測；在此寫明，執行的排程就是 config hash `235199cd` 的排程。
- **草稿 A 本文的 c_warm 定義與樣本數是舊的**（haiku）：已更新草稿；登記檔不修改，以本修訂為準。

沒有發現問題的檢查：`calib` 在既有各量上的行為（新舊 binary 同一份樣本清單的駐留、fault 與 warmer 欄位相同）、`summarize.py` 在既有各量上的輸出（拿掉熱讀樣本時新舊逐字相同）、新兩種量的有效性規則（各種錯的 minflt、majflt、primed、pages、cold 都被剔除）、排程（15,500 個樣本、120 格、熱讀每格 150 個）。
