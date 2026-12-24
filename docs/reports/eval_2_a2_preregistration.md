# Eval-2 事前登録（Stage A2: 収束・パターン表現力改善の追加学習）

この文書は、Stage A (`eval-2-stage-a-learning-20261223-01`) の結果分析および 16,384 局面での予備確認に基づき、収束不足（`epochs=300, rate=0.10`）とパターン表現力不足を解消するための追加学習（Stage A2）を事前登録する。Stage A の登録条件および原証拠は変更しない。

## 1. 実験識別と固定資産ハッシュ

- **Stage ID**: `eval-2-stage-a2-learning-20261224-01`
- **基準ソース**: `research/eval-2`（起動時に `source-manifest.json` へ全登録ソースのSHA-256を記録する）
- **教師台帳・保護資産・除外**: Stage A と同一（`dataset.sqlite3`, `population.json`, `regression_benchmark.json`, 保護対局 145 件除外）
- **データ分割**:
  - `train`: `101,066` 局面（`cohort.seq` 昇順、保護対局除外済み）
  - `validation`: `2,211` 局面（`cohort.seq` 昇順、保護対局除外済み）

## 2. 比較候補（2候補 / 101,066局面）

全候補で `anchors = (16, 36, 52)`（3段階 `linear` 補間）、`scale = 100000` を共通とする。

### パターン集合

1. `lines_diags`: Stage A と同一（`line4`, `edge8`, `diagonal8`, `corner3x3`, `line8_row2`, `diag6`、1段階 40,176 列、3段階 120,528 列）
2. `rich`: `lines_diags` に `line8_row3`（3行目8マス、6,561列）・`diag7`（7マス対角線、2,187列）・`diag5`（5マス対角線、243列）を追加（1段階 49,167 列、3段階 147,501 列）

### 候補一覧

| 候補ID | パターン集合 | 段階処理 | 目的関数 | `rate` | `momentum` | `alpha` | `epochs` | `patience` |
|---|---|---|---|---:|---:|---:|---:|---:|
| `lines_lin_reg_r20` | `lines_diags` | `linear` | `regression` | 0.20 | 0.85 | 0.0003 | 1000 | 60 |
| `rich_lin_reg_r20` | `rich` | `linear` | `regression` | 0.20 | 0.85 | 0.0005 | 800 | 60 |

## 3. 予算・監視・停止条件

- **合計wall-clock上限**: 7,200秒（2時間）
- **資源監視**: AC電源必須、空きメモリ 2 GiB 未満または空きディスク 8 GiB 未満で安全停止
- **選定基準**: `validation regret`（主指標）、`validation top1_accuracy`、`validation rmse`、および高速化後の評価速度とのバランスで Stage B（探索検証）への投入候補を決める。
