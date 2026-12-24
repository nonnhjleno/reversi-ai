# Eval-2 事前登録（Stage B: 大規模探索検証）

この文書は、Stage A / Stage A2 完了後に実施する大規模探索検証（Stage B）の実験条件・比較対象・局面集合・評価指標・停止条件を事前登録する。

## 1. 実験識別と共通探索契約

- **Stage ID**: `eval-2-stage-b-search-20261224-01`
- **探索設定**: `Alpha-Beta`、Bitboard、`move_ordering = adap-d3-ekh-m1`、TT 無効（`capacity = 0`）、1ワーカー、AC電源接続。
- **Speed-3 s5 統合**: `share_leaf_mask`, `skip_leaf_coordinates`, `known_coordinate` を共通適用する（`W0+s5` のみ `unroll_w0_sum`、`Eval-1 L3` / `Eval-1B L4` / `Eval-2` は各モデルの `unrolled` を `masked_bitboard_evaluator` として渡す）。
- **禁止事項**: 正式独立評価資産および Eval-1/Eval-1B `test` 分割（50,851局面）は使用しない。

## 2. 比較対象

1. `W0`: `manual-mobility`（基準、`speed_options=()`）
2. `W0+s5`: `manual-mobility` + Speed-3 s5
3. `Eval-1 L3+s5`: `../eval-1/research_data/eval-1/eval1-l3-weights.json` (`Eval1Model.unrolled`) + s5
4. `Eval-1B L4+s5`: `../eval-1b/research_data/eval-1b/fit-100000.json` (`SparseModel.unrolled`) + s5
5. `Eval-2 候補+s5`: 高速化済み `Eval2Model.unrolled` + s5（Stage A `lines_lin_reg@101k`、および Stage A2 完了後の有望候補 `lines_lin_reg_r20` / `rich_lin_reg_r20` から選定）

## 3. 開発探索集合と規模

保護対局・学習データを除外した開発検証集合および既存の独立回帰ベンチマークを使用する。

1. **固定深度探索 (`D4`, `D6`)**: `validation` 先頭 **200 局面**（保護対局除外済み）。
2. **時間探索 (`6.5秒`, `9.0秒`)**: `validation` 先頭 **144 局面**（`internal_limit_seconds = 6.5 / 9.0`、安全停止余裕あり）。
3. **独立 Game Analysis 回帰**: `../game-analysis-1/evaluation_results/game-analysis-1/20261219-01/regression_benchmark.json`（SHA-256: `4a48a874c0a15c495492d5573129f60d9ba4fd1cb138b289a2f69f1e939446c1`）。
4. **終盤 oracle 照合**: 空き 8 以下の局面における `exact_endgame` との手選択・石差一致確認。

## 4. 記録指標と段階分離

- **段階分離**: 序盤（石数 4〜24）、中盤（25〜44）、終盤（45〜64）を分離して集計し、特に中盤の regret 改善を重点確認する。
- **記録項目**: 評価器単体費用（µs/eval）、固定深度探索時間、NPS、ノード数、完了深度、Egaroucid level 5 全合法手教師に対する regret、最善同値手一致率（top1）、実応答時間・時間超過件数、プロセスメモリ、モデル容量（bytes）。

## 5. 停止・安全条件

- 高負荷学習プロセス（Stage A2 等）と並行実行しない。
- AC切断・バッテリー20%以下、空きメモリ 2 GiB 未満、空きディスク 8 GiB 未満で安全停止する。
- Stage B の結果を基に安全性（時間超過 0、不正手 0、例外 0）と中盤・全体の regret 改善を確認した候補のみ Stage C（開発用対局: 6.5秒・9秒各20ペア40局）へ進める。
