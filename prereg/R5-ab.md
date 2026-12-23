# R5-ab：R5 護欄第 4 條計時比對的種子與指令

> 起草：2026-12-23。branch `r5-workload`。PI 確認後登記（2026-12-23），存成 `prereg/R5-ab.md`，之後不再修改。
> 原因：`prereg/R5.md`（320f8bb）〈護欄第 4 條的計時比對〉寫明 bootstrap 的 rng seed「另行登記」。R5.md 登記後不再修改，所以種子與確切指令另寫一份，在比對開跑前登記。

## 登記的內容

- **rng seed。** 20261223。`judge` 以 `--rng-seed 20261223` 執行；其他設定（seed 1 到 10、交錯順序、36 格、10,000 次重抽、[−5%, +5%]）照 `prereg/R5.md`，不在這裡改。
- **old build。** final batch 跑的 commit，`--old-sha256` 給 final batch 記錄的 harness sha256（`results/final-<sha12>/batch.json`）。重新編出的 binary 的 sha256 不同時，腳本拒絕，不跑。gcc 15.2.0 對同一份 source 的輸出逐 byte 相同（`r5-ab` 檢查過），所以同一台機器、同一個 gcc 重編應該得到相同的 sha256；不同時照實回報，由 PI 決定。
- **new build。** R5 batch 要用的 commit（`r5-impl` 合併 main 之後的 commit），`--new-sha256` 給那個 commit 編出的 harness sha256，與 R5 batch 記錄的 sha256 相同。
- **指令。**

```
scripts/bench_lock.sh python3 scripts/r3_binary_ab.py run --old <final batch commit> --old-sha256 <final batch harness sha256> --new <R5 commit> --new-sha256 <R5 harness sha256>
python3 scripts/r3_binary_ab.py judge <run 的輸出目錄> --rng-seed 20261223
```

- **時機。** SJ 預約的時段裡，R5 的 idx hotset 產生之前或之後皆可，R5 batch 之前判定。沒通過時 R5 batch 不開跑，由 PI 決定（`prereg/R5.md`）。
