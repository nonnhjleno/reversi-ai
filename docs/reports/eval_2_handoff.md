# Eval-2 引き継ぎ

更新日時: 2026-12-24 21:43 JST（ブランチ `research/eval-2`、作業場所 `evaluation_results/worktrees/eval-2`）

## 1. 遵守状況と固定資産保護

- `AGENTS.md`（Ponytail lite 方針）を維持。
- Eval-1B由来のCRLF/LF差13ファイルは変更・コミットせず保全している。
- 既存教師台帳 `../eval-1b/research_data/eval-1b/dataset.sqlite3`（SHA-256 `1d56ea5a8641318962d91e5a281abc834a55a8ed1fac12926c43fa7b3b57fb6a`）、Stage A 原証拠 `research_data/eval-2-stage-a/`、Stage A2 原証拠 `research_data/eval-2-stage-a2/`、Stage B 原証拠 `research_data/eval-2-stage-b/`、Eval-1B原証拠、凍結Candidate-C、正式独立評価資産は一切変更していない。

## 2. 完了済み工程（Stage A・A2・B）

- **Stage A** (`eval-2-stage-a-learning-20261223-01`): 24/24 完了。`lines_lin_reg@101k` が最良（`rmse=9.016, regret=2.933, top1=0.490`）。
- **Stage A2** (`eval-2-stage-a2-learning-20261224-01`): 2/2 完了（53m51s, `exit_code=0`）。
  - `lines_lin_reg_r20@101k`: `rmse=7.376, regret=2.411, top1=0.5260`, `22.56 µs/eval`, `986.4 KB`
  - `rich_lin_reg_r20@101k`: `rmse=6.959, regret=2.186, top1=0.5540`, `27.66 µs/eval`, `1,230.5 KB`
- **Stage B** (`eval-2-stage-b-search-20261224-01`): **42/42 全タスク完了**（`worker-exit.json`: PID `47996`, UTC `2026-12-24T08:09:40Z`）。
  - `timed_9_0s` の `limit_ns=None` 修正は既存36タスクのチェックポイント・条件に影響せず、失敗ログは `events.jsonl` に保全済み。
  - 評価単体・固定 D6 では `eval2_rich` が最良（`regret=0.875, top1=0.760`）だが、6.5秒・9.0秒の時間制限探索では `eval1b_l4`（`7.26 µs/eval`, 6.5秒 `regret=0.493`, 9.0秒 `0.563`）が平均 regret・完了深度で最良、`eval2_lines`（`19.43 µs/eval`, 6.5秒 `regret=0.597`, 中盤 `0.758`）が続いた。
  - 詳細は [eval_2_final.md](eval_2_final.md) を参照。

## 3. 完了済み Stage C 開発用対局（`eval-2-stage-c-match-20261224-01`）

- **事前登録**: [eval_2_stage_c_preregistration.md](eval_2_stage_c_preregistration.md)（および分離追補 [eval_2_stage_c2_preregistration.md](eval_2_stage_c2_preregistration.md)）
- **ランナー**: [eval_2_stage_c.py](../../tools/eval_2_stage_c.py)・[eval_2_stage_c_player.py](../../tools/eval_2_stage_c_player.py)（`mypy`・`ruff` 合格）
- **`c65`（6.5秒条件・20ペア40局 完了）**: `eval2_lines` vs 凍結 Candidate-C は **25勝 14敗 1分（勝点率 `0.6375`、平均石差 `+10.075` 石、黒 11-8-1 / 白 14-6-0、安全性違反 `0`、平均深度 `7.63`、NPS `30,188`）**。
- **`c90`（9.0秒条件・20ペア40局 完了）**: `eval2_lines` vs `w0_s5_9s` は **28勝 11敗 1分（勝点率 `0.7125`、平均石差 `+8.000` 石、黒 15-4-1 / 白 13-7-0、安全性違反 `0`、平均深度 `7.83`、NPS `30,210`）**。
- **状態確認・集計**:
  - `C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe -B -m tools.eval_2_stage_c status research_data/eval-2-stage-c`
  - `C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe -B -m tools.eval_2_stage_c analyze research_data/eval-2-stage-c --stage c`
- **再開（停止時）**:
  - `C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe -B -m tools.eval_2_stage_c run research_data/eval-2-stage-c --stage c`（`development_pairs.run_pairs` により完了済みペアを再利用して再開）

## 4. 最終品質検証・残事項

- Quality Full (`evaluation_results/quality-801862ee530546f6abf29df80c0e87b6/quality.json`): `environment`, `model`, `typing_scope`, `dependencies`, `lint`, `format`, `typing`, `smoke` はすべて **PASS**。`pytest` は **2,873 passed, 2 failed**（日本語 Windows `tasklist` CP932 出力の `PYTHONUTF8=1` デコード起因 2 件、通常実行では `271 passed`）。
- メモリ・ZIP 容量: `eval2_lines` ピーク作業集合 `46.73 MiB`、圧縮 ZIP `211,646 bytes`。
- Python 3.14 実機確認および Stage C2（`eval1b_l4` 対局）は未実施（`research/eval-2` へ日本語コミット済み、`main` 統合・push・正式採用・Candidate-E 評価は未実施）。
