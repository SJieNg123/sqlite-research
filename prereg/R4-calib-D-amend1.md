# 探測 D 修訂 1：開跑前補的描述欄位

> 修訂 `prereg/R4-calib-D.md`（commit 9dafffe），原檔不修改。寫於 2026-12-11，使用者核准 D 時要求。D 還沒有任何 `test.db` 上的資料。

## 補的記錄（只描述，不影響判定，不需要 root）

`hdr1_delay_run.py` 寫進結果目錄的 `env.txt`：

- `db_block_device`：`test.db` 所在的檔案系統與區塊裝置（`findmnt` 加 `lsblk`）。
- `scratch_dir`、`scratch_block_device`：程式檢查的 scratch 檔放在 `model/microbench/build/`，記下那裡的檔案系統與區塊裝置。正式執行不用 scratch 檔。
- `nvme_core_default_ps_max_latency_us`：`/sys/module/nvme_core/parameters/default_ps_max_latency_us` 的值。

寫這份修訂時讀到的值：兩者都是 `/dev/nvme1n1 xfs disk=nvme1n1`；`default_ps_max_latency_us` 是 100000。

## 補的回報

判定之外，回報每一格 `t_ns` 的中位數，用來看延遲是不是只跟 d 有關、跟等法無關（使用者 2026-12-11）。這一項只描述，不改變判定。`judge.txt` 原本就印出每格各結果（P1、P4、其他）的 `t_ns` 中位數；不分結果的每格中位數在回報時另外從 `raw.csv` 算。

設計、config hash（`88d934c3`）、有效性、檢查與判定都不變。
