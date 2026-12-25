# Eval-2 引き継ぎ（完了・Eval-3 へ引き継ぎ）

更新日時: 2026-12-25 14:57 JST（ブランチ `research/eval-2`、作業場所 `evaluation_results/worktrees/eval-2`）

## 1. 遵守状況と固定資産保護

- `AGENTS.md`（Ponytail lite 方針）を維持。
- Eval-1B由来のCRLF/LF差13ファイルは変更・コミットせず保全している。
- 既存教師台帳 `../eval-1b/research_data/eval-1b/dataset.sqlite3`（SHA-256 `1d56ea5a8641318962d91e5a281abc834a55a8ed1fac12926c43fa7b3b57fb6a`）、`benchmark_sets/phase0/development.json`（SHA-256 `59dcc82a4365dfbad5403a834558fe66d8522c3e9d8d3a4cfaee7f388db34c13`）、凍結 Candidate-C ZIP（SHA-256 `0e0ac3ce5604684b50ca7b0dbfc5b82575e36c1a80a72c844f95593349c48d91`）、Stage A / A2 / B / C 原証拠、Eval-1B原証拠、正式独立評価資産は一切変更していない。

## 2. 完了済み工程（Stage A・A2・B・C・C2）

- **Stage A** (`eval-2-stage-a-learning-20261223-01`): 24/24 完了。`lines_lin_reg@101k` が最良（`rmse=9.016, regret=2.933, top1=0.490`）。
- **Stage A2** (`eval-2-stage-a2-learning-20261224-01`): 2/2 完了（53m51s, `exit_code=0`）。
  - `lines_lin_reg_r20@101k`: `rmse=7.376, regret=2.411, top1=0.5260`, `22.56 µs/eval`, `986.4 KB`
  - `rich_lin_reg_r20@101k`: `rmse=6.959, regret=2.186, top1=0.5540`, `27.66 µs/eval`, `1,230.5 KB`
- **Stage B** (`eval-2-stage-b-search-20261224-01`): **42/42 全タスク完了**（`worker-exit.json`: PID `47996`, UTC `2026-12-24T08:09:40Z`）。
- **Stage C** (`eval-2-stage-c-match-20261224-01`, `eval2_lines`): **80局完了**。
  - `c65`（6.5秒・20ペア40局）: vs 凍結 Candidate-C **25勝 14敗 1分（勝点率 `0.6375`、平均石差 `+10.075` 石、安全性違反 `0`、平均深度 `7.63`、NPS `30,188`）**。
  - `c90`（9.0秒・20ペア40局）: vs `w0_s5_9s` **28勝 11敗 1分（勝点率 `0.7125`、平均石差 `+8.000` 石、安全性違反 `0`、平均深度 `7.83`、NPS `30,210`）**。
- **Stage C2** (`eval-2-stage-c2-l4-20261224-01`, `eval1b_l4`): **80局完了**（PID `47176`, 2026-12-25 14:27:32 JST `worker-exit.json`, 全252ファイル [inventory.json](../../research_data/eval-2-stage-c2/inventory.json) ハッシュ一致）。
  - `c65_l4`（6.5秒・20ペア40局）: vs 凍結 Candidate-C **32勝 7敗 1分（勝点率 `0.8125`、95% CI `[0.512, 1.000]`、平均石差 `+16.325` 石、黒 17-2-1 / 白 15-5-0、安全性違反 `0`、平均深度 `7.13`、NPS `13,406`）**。
  - `c90_l4`（9.0秒・20ペア40局）: vs `w0_s5_9s` **29勝 11敗 0分（勝点率 `0.7250`、95% CI `[0.424, 1.000]`、平均石差 `+12.350` 石、黒 15-5-0 / 白 14-6-0、安全性違反 `0`、平均深度 `7.50`、NPS `14,367`）**。

## 3. Quality Full 修正・Python 3.14 互換性検証

- **Quality Full 修正**（[test_quality.py](../../tests/test_quality.py)）: `tasklist` バイト列取得＋CP932/UTF-8 復号および回帰テストを追加し、`PYTHONUTF8=1` 環境での Quality Full（[quality.json](../../evaluation_results/quality-12d536df8c994cf1b6f212c7ecdb48bd/quality.json)）全工程 PASS（`2,876 passed`）を確認。
- **Python 3.14.11 確認**（`evaluation_results/worktrees/eval-1/research_data/eval-1/py314/python.exe`、1コア固定）: モデル読込・出力が Python 3.13.5 と完全一致（標準ライブラリのみ）、`reversi.py` 直接プロトコル・`eval1b_l4`・`eval2_lines` 6.5s/9.0s 実通信が全制約に適合（ピーク `23.78〜53.18 MiB`）。

## 4. Eval-3 への引き継ぎ事項

- 詳細比較と優先研究（index 生成費用削減・差分更新・L4/lines/rich 段階別ハイブリッド・重い評価器と TT 再検証・ビットパッキング・量子化/圧縮）は [eval_2_final.md](eval_2_final.md) にまとめた。
- 未実施事項: `eval1b_l4` と `eval2_lines` の直接対局、正式独立評価（50ペア100局）、`main` 統合・push、Candidate-E の正式採用。
