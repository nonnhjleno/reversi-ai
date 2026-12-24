# Eval-2 事前登録（Stage C: 開発用対局検証）

この文書は、Stage B (`eval-2-stage-b-search-20261224-01`) の結果を踏まえて実施する開発用対局（Stage C）の候補・対戦相手・開局・seed・時間契約・停止条件・採否基準を事前登録する。

## 1. 実験識別と候補選定理由

- **Stage ID**: `eval-2-stage-c-match-20261224-01`
- **対象候補**: `eval2_lines`（`research_data/eval-2-stage-a2/checkpoints/stage-101066-lines_lin_reg_r20.model.json` + Speed-3 s5 + TT 無効 + Bitboard + `adap-d3-ekh-m1`）
- **選定理由**: Stage B において `eval2_rich` は固定 D6（`regret=0.875`）で最良だったが、時間制限探索（6.5秒・9.0秒）では評価費用（`27.45 µs/eval`）の影響により `eval2_lines`（`19.43 µs/eval`, 6.5秒 `regret=0.597`, 中盤 `0.758`, 9.0秒 `regret=0.604`）が上回ったため、Eval-2 から `eval2_lines` を Stage C の主候補として進める。
- **注記（Eval-1B L4 との分離）**: Stage B では `Eval-1B L4`（`eval1b_l4`, `7.26 µs/eval`）が 6.5秒（`regret=0.493`, 完了深度 `8.11`）・9.0秒（`regret=0.563`, 完了深度 `8.17`）で最も低い平均 regret を示した。既存計画（`docs/reports/eval_2_handoff.md`）では凍結 Candidate-C および 9秒同等構成との対局が予定されており、`eval1b_l4` との比較は既存実験と分離して `eval_2_stage_c2_preregistration.md` に別途事前登録する。

## 2. 対局構成（各20ペア・40局、計80局）

### 2.1 6.5秒条件（`c65`：20ペア・40局）

- **候補 (A)**: `eval2_lines`（`target_ns=7_000_000_000, limit_ns=6_500_000_000, new_depth_margin_ns=1_000_000_000, stop_margin_ns=500_000_000, max_depth=6, research_depth='time'`）
- **相手 (B)**: 凍結 Candidate-C（`submissions/candidate-c/ranger-candidate-c-adap-d3-ekh-m1-20261218-2a891a8.zip`、SHA-256: `0e0ac3ce5604684b50ca7b0dbfc5b82575e36c1a80a72c844f95593349c48d91` を展開した無改変ソース、6.5秒探索）

### 2.2 9.0秒条件（`c90`：20ペア・40局）

- **候補 (A)**: `eval2_lines`（`target_ns=9_500_000_000, limit_ns=None, new_depth_margin_ns=1_000_000_000, stop_margin_ns=500_000_000, max_depth=6, research_depth='time'`）
- **相手 (B)**: 9秒同等構成 `w0_s5_9s`（`manual-mobility` W0 + Speed-3 s5 + TT 無効 + Bitboard + `adap-d3-ekh-m1`、同一 9.0秒時間契約）

## 3. 開局・seed・プロトコル・監視条件

- **開局母集合**: `benchmark_sets/phase0/development.json`（SHA-256: `59dcc82a4365dfbad5403a834558fe66d8522c3e9d8d3a4cfaee7f388db34c13`、8手配置 1,000序盤）
- **開局抽出**: `harness.openings.select_entries(population, count=20, seed=20261224)` による非復元抽出 20 序盤（`c65`・`c90` 共通）。各序盤で先後を入れ替えた 2 局（1 ペア）を実施する。
- **role seed**: ペア番号 `i`（0〜19）・leg `l`（0〜1）ごとに決定的に付与する（`seed_a = 2026122400 + i * 4 + l * 2`, `seed_b = seed_a + 1`）。
- **プロトコル上限**: `startup_timeout = 5.0s`, `command_timeout = 1.0s`, `genmove_timeout = 10.0s`。
- **実行資源・安全停止**: 1ワーカー、AC電源必須（`battery_stop_percent = 20`）、空きメモリ 2 GiB 未満・空きディスク 8 GiB 未満で停止。他の高負荷実験と並行実行しない。
- **再開契約**: `tools.development_pairs.run_pairs` によりペア単位で `complete.json`（SHA-256 inventory）と `environment.json` を検証し、完了済みペアのみ再利用する。

## 4. 評価指標と採否基準（参考評価）

- **記録項目**: 勝敗・勝点率、平均石差、開局ペア単位の95%信頼区間（`harness.statistics.confidence_interval`）、黒番・白番別成績、時間超過（6.5秒条件: `> 7.0s`、9.0秒条件: `> 9.5s` および `> 10.0s`）・不正手・異常終了件数、探索深度・NPS、CPU・AC電源・メモリ状態。
- **採用判断基準**:
  - 安全性違反（時間超過・不正手・異常終了）が 0 件であること。
  - 勝点率および開局ペア単位の95%信頼区間下限が 0.50 を明確に上回る改善を示すこと。
  - 本実験は開発用序盤を用いた参考評価（descriptive）であり、正式独立評価（held-out 50ペア・100局）の代替とはしない。
