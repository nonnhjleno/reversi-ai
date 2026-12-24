# Eval-2 追補事前登録（Stage C2: Eval-1B L4 開発用対局比較）

この文書は、Stage B (`eval-2-stage-b-search-20261224-01`) で最も低い平均 regret を示した `Eval-1B L4`（`eval1b_l4`）について、Stage C（`eval-2-stage-c-match-20261224-01`）と同一の開局・時間契約・対戦相手で実戦棋力を検証するための追補事前登録である。Stage C 本体の実験条件・原証拠とは分離して管理する。

## 1. 実験識別と目的

- **Stage ID**: `eval-2-stage-c2-l4-20261224-01`
- **対象候補**: `eval1b_l4`（`../eval-1b/research_data/eval-1b/fit-100000.json` `models.l4` + Speed-3 s5 + TT 無効 + Bitboard + `adap-d3-ekh-m1`）
- **目的**: Stage B で `eval1b_l4` が 6.5秒（`regret=0.493`, 完了深度 `8.11`, `41,043 NPS`）・9.0秒（`regret=0.563`, 完了深度 `8.17`, `32,378 NPS`）と優秀だった一方、既存の Eval-2 計画には直接対局が登録されていなかったため、同一条件で実戦成績を測定し、`eval2_lines` との比較根拠を得る。

## 2. 対局構成（各20ペア・40局、計80局）

- **6.5秒条件 (`c65_l4`)**: `eval1b_l4`（6.5秒） vs 凍結 Candidate-C（6.5秒）
- **9.0秒条件 (`c90_l4`)**: `eval1b_l4`（9.0秒） vs `w0_s5_9s`（9.0秒）
- 開局（`development.json`, `seed=20261224`, 20序盤）・role seed・プロトコル上限・資源監視・集計指標は `eval_2_stage_c_preregistration.md` と同一とする。
