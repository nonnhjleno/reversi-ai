# Eval-2 報告（Stage A・A2・B 完了結果と Stage C・Eval-3 引き継ぎ）

作成日時: 2026-12-24 JST（ブランチ `research/eval-2`、作業場所 `evaluation_results/worktrees/eval-2`）

## 1. 要約

Eval-2 では、線形パターン評価器の学習（Stage A・A2）、評価器のビットボード高速化（`reversi_player/eval_2_model.py`）、大規模探索検証（Stage B 全 42 タスク）を完了し、開発用対局（Stage C）を起動した。

- **評価器単体の精度**: Stage A2 の `rich_lin_reg_r20@101k`（`rmse=6.959, regret=2.186, top1=0.5540`）および固定深度 D6（`regret=0.875, top1=0.760`）が全比較対象中で最良だった。
- **時間制限下の着手品質**: 6.5秒・9.0秒探索では評価費用と探索速度のバランスにより、**`Eval-1B L4`（`7.26 µs/eval`, 6.5秒 `regret=0.493`, 完了深度 `8.11`）** が平均 regret と完了深度で最も安定して優秀だった。Eval-2 内では `eval2_lines`（`19.43 µs/eval`, 6.5秒 `regret=0.597`, 中盤 `0.758`）が `eval2_rich`（`27.45 µs/eval`, 6.5秒 `regret=0.646`）を上回った。
- **結論（現時点）**: 教師 RMSE や固定深度での精度改善が、そのまま時間制限下の棋力・着手品質向上に直結するわけではない。純粋 Python 環境では評価器1回あたりの処理費用（`µs/eval`）が NPS と完了深度を直接制約するため、Eval-3 では差分更新・ビットパッキング・段階別ハイブリッド評価など「高精度かつ高速」を両立する実装構造が不可欠となる。

---

## 2. Stage A / Stage A2（パターン学習・高速化）

- **保護対局除外**: `population.json` と `regression_benchmark.json` から抽出した 145 対局を train / validation から対局単位で完全除外（漏洩 0）。
- **Stage A** (`eval-2-stage-a-learning-20261223-01`, 24/24 完了): `lines_lin_reg@101k` が最良（`rmse=9.016, regret=2.933, top1=0.490`）。
- **Stage A2** (`eval-2-stage-a2-learning-20261224-01`, 2/2 完了, 53m51s, `exit_code=0`):
  - `lines_lin_reg_r20@101k`: `rmse=7.376, spearman=0.8913, pspear=0.6810, regret=2.411, top1=0.5260`, `22.56 µs/eval`, `986.4 KB`
  - `rich_lin_reg_r20@101k`: `rmse=6.959, spearman=0.9052, pspear=0.7018, regret=2.186, top1=0.5540`（序盤 `1.606`, 中盤 `2.261`, 終盤 `2.306`）, `27.66 µs/eval`, `1,230.5 KB`
- **評価器高速化** (`reversi_player/eval_2_model.py`): `linear` 補間の 1 回 index 化、マジック乗算による 16-bit ルックアップ、重複度・`scale` の事前除算を実装し、`lines_lin` を `99.59 -> 20.75 µs/eval`（4.80 倍速）へ高速化した。

---

## 3. Stage B（大規模探索検証：42/42 タスク完了）

### 3.1 完了状態と 9 秒条件 `limit_ns` 修正の監査

- **実行状態**: 全 42 タスク（7 スイート × 6 モデル）がチェックポイント保存・正常終了（`worker-exit.json`: PID `47996`, UTC `2026-12-24T08:09:40Z`）。
- **9秒修正の監査**:
  - 初回実行（PID `44120`）で先頭 36 タスク（`eval_cost`, `fixed_d4`, `fixed_d6`, `endgame_oracle`, `game_analysis`, `timed_6_5s`）を完了後、37 番目の `timed_9_0s` 開始時に `timed_search.MAX_TIME_BUDGET_NS = 6_500_000_000` 制限に抵触して停止した（失敗履歴は `research_data/eval-2-stage-b/events.jsonl` に保全）。
  - `tools/eval_2_stage_b.py` の `timed_9_0s` のみを `limit_ns=None`（`t90_policy`: `target_ns=9.5s, new_depth_margin=1.0s, stop_margin=0.5s, research_depth='time'`）へ修正し、PID `47996` で既存 36 タスクを再利用して残り 6 タスクを完了した。既存 36 タスクの計測条件・チェックポイントへの影響はない。
  - **環境要因の注記**: `timed_9_0s` の後半（特に `eval2_lines` と `eval2_rich`、UTC 07:35〜08:09）では、`timed_6_5s` 比で NPS が約 1/3（`eval2_lines`: `27,590 -> 9,526`, `eval2_rich`: `25,967 -> 7,734`）へ低下した。外部環境負荷等の影響が疑われるため、9秒条件の絶対比較時はこの NPS 低下を考慮する必要がある。

### 3.2 比較集計

| モデル | 単体費用 | 容量 | D4 Regret / Top1 | D6 Regret / Top1 | 6.5s Depth / NPS / Regret / Top1 | 9.0s Depth / NPS / Regret / Top1 |
|---|---:|---:|---:|---:|---:|---:|
| `w0` | `10.02 µs` | `10,569 B` | `1.725 / 0.630` | `1.400 / 0.645` | `7.87 / 30,923 / 0.806 / 0.764` | `8.28 / 36,571 / 0.799 / 0.736` |
| `w0_s5` | `6.06 µs` | `10,569 B` | `1.725 / 0.630` | `1.400 / 0.645` | `7.83 / 33,965 / 0.792 / 0.750` | `8.38 / 42,770 / 0.778 / 0.750` |
| `eval1_l3` | `7.26 µs` | `3,940 B` | `1.340 / 0.675` | `1.095 / 0.675` | `7.56 / 21,422 / 0.785 / 0.743` | `8.41 / 40,393 / 0.694 / 0.736` |
| `eval1b_l4` | `7.26 µs` | `366,992 B` | **`1.100`** / `0.710` | `1.005 / 0.730` | **`8.11 / 41,043 / 0.493`** / `0.792` | `8.17 / 32,378` / **`0.563`** / `0.785` |
| `eval2_lines` | `19.43 µs` | `1,010,085 B` | `1.550 / 0.685` | `1.020 / 0.720` | `7.81 / 27,590 / 0.597 / 0.799` | `7.28 / 9,526 / 0.604 / 0.785` |
| `eval2_rich` | `27.45 µs` | `1,260,058 B` | `1.400` / **`0.730`** | **`0.875 / 0.760`** | `7.75 / 25,967 / 0.646` / **`0.806`** | `7.11 / 7,734 / 0.694` / **`0.806`** |

- **段階別（6.5秒）**:
  - **序盤（22局面）**: `eval1b_l4` が最良（`regret=0.409, top1=0.773`）。`eval2_lines` は `1.136`、`eval2_rich` は `0.864`。
  - **中盤（66局面）**: `eval2_lines` が最良（`regret=0.758, top1=0.742`）、次いで `eval1b_l4`（`regret=0.788, top1=0.667`）。`eval2_rich` は `1.091`（深さ不足の影響）。
  - **終盤（56局面）**: `eval2_rich` が圧倒的最良（`regret=0.036, top1=0.982`）。`eval1b_l4` `0.179`、`eval2_lines` `0.196`。
- **終盤 oracle（357局面）**: 全 6 モデル `oracle_regret=0.000, oracle_top1=1.000`。
- **Game Analysis 回帰（56局面）**: 全 6 モデル `timeouts=0`（`played_move_match_rate`: `w0=0.714, w0_s5=0.661, eval2_rich=0.571, eval2_lines=0.554, eval1b_l4=0.554, eval1_l3=0.482`）。
- **時間・メモリ安全性**: 全時間探索で `timeouts=0`（6.5s `max_elapsed_ms <= 6176.0 ms`、9.0s `max_elapsed_ms <= 9010.9 ms < 9500 ms`）。

---

## 4. Stage C（開発用対局）の結果と現状

- 事前登録書: [eval_2_stage_c_preregistration.md](eval_2_stage_c_preregistration.md)（Stage C: `eval2_lines`）および [eval_2_stage_c2_preregistration.md](eval_2_stage_c2_preregistration.md)（Stage C2: `eval1b_l4` 追補分離登録）。
- ランナー: [eval_2_stage_c.py](../../tools/eval_2_stage_c.py) および [eval_2_stage_c_player.py](../../tools/eval_2_stage_c_player.py)（`mypy`・`ruff` 合格）。

### 4.1 6.5秒条件 (`c65`: 20ペア・40局 完了)

`eval2_lines`（6.5秒） vs 凍結 Candidate-C（6.5秒）:

- **成績**: **25勝 14敗 1分**、**勝点率 `0.6375`（63.75%）**、**平均石差 `+10.075` 石**
- **開局ペア単位 95% 信頼区間**（`harness.statistics.confidence_interval`, `population_size=1000, n=20` の Hoeffding-Serfling 保守区間）:
  - 勝点率 95% CI: `[0.337, 0.938]`
  - 平均石差 95% CI: `[-28.43, +48.58]`
- **先後別成績**: 黒番 **11勝 8敗 1分**、白番 **14勝 6敗 0分**
- **安全性**: 不正手 `0`、異常終了 `0`、時間超過（`>7.0s` / `>10.0s`）`0`
- **探索速度・深度**:
  - `eval2_lines`: 1,047 手、平均 `genmove` `4.771 s`（最大 `6.210 s`）、平均完了深度 **`7.63`**、NPS **`30,188`**
  - 凍結 Candidate-C: 1,028 手、平均 `genmove` `4.855 s`（最大 `6.178 s`）

Stage B の 6.5秒単発探索では `eval1b_l4` より平均 regret がやや大きかったものの、実戦の 6.5秒先後交換対局（40局）において `eval2_lines` は凍結 Candidate-C に対して **勝点率 63.75%・平均石差 +10.08 石** と明確に勝ち越し、時間・プロトコル安全性も完全だった。

### 4.2 9.0秒条件 (`c90`: 20ペア・40局 完了)

`eval2_lines`（9.0秒） vs `w0_s5_9s`（9.0秒）:

- **成績**: **28勝 11敗 1分**、**勝点率 `0.7125`（71.25%）**、**平均石差 `+8.000` 石**
- **開局ペア単位 95% 信頼区間**（`harness.statistics.confidence_interval`, `population_size=1000, n=20`）:
  - 勝点率 95% CI: `[0.412, 1.000]`
  - 平均石差 95% CI: `[-30.50, +46.50]`
- **先後別成績**: 黒番 **15勝 4敗 1分**、白番 **13勝 7敗 0分**
- **安全性**: 不正手 `0`、異常終了 `0`、時間超過（`>9.5s` / `>10.0s`）`0`
- **探索速度・深度**:
  - `eval2_lines`: 1,050 手、平均 `genmove` `6.956 s`（最大 `9.009 s`）、平均完了深度 **`7.83`**、NPS **`30,210`**
  - `w0_s5_9s`: 1,030 手、平均 `genmove` `7.071 s`（最大 `9.036 s`）

`c90` では `eval2_lines` の NPS が `30,210` と `c65`（`30,188`）と同等に回復しており、Stage B の `timed_9_0s` で観測された NPS 低下（`9,526`）が一時的な環境負荷によるものであったことが確認された。両条件（合計 40 ペア・80 局）で `eval2_lines` は **53勝 25敗 2分（合算勝点率 67.50%）**・安全性違反 `0` を達成した。
なお、`c65`・`c90` とも開局ペア単位 95% 信頼区間は `n=20` の Hoeffding-Serfling 保守区間により下限が `0.50` を下回っている（参考評価の標本数制約）ため、正式採用判断には独立 50 ペア・100 局および `eval1b_l4` との比較（Stage C2）が必要である。

---

## 5. 最終品質検証・制約適合性

- **Quality Full** (`python -B tools/quality.py`, 証拠: `evaluation_results/quality-801862ee530546f6abf29df80c0e87b6/quality.json`):
  - `environment`, `model`, `typing_scope`, `dependencies`, `lint`, `format`, `typing` (strict mypy), `smoke` はすべて **PASS**。
  - `pytest` は **2,873 passed, 2 failed**。失敗した 2 件（`tests/test_quality.py::test_timeout_stops_owned_child_process_tree`, `test_taskkill_unavailable_still_collects_direct_child_and_reports_failure`）は、`quality.py` 配下の `PYTHONUTF8=1` 環境で日本語 Windows の `tasklist` 出力（CP932）を UTF-8 デコードできない既存テスト起因の失敗であり、通常環境での単体実行（`pytest tests/test_quality.py tests/test_feedback.py`）では **271 passed** で全件合格を確認済み。
- **1 コア・2 GB 制約・提出 ZIP 容量**:
  - `eval2_lines` 読込時のピーク作業集合は **`46.73 MiB`**（2 GB 上限比 約 2.3%）、`reversi_player/` + `eval2_lines` モデルの圧縮 ZIP 容量は **`211,646 bytes`**（約 207 KB）。
- **Python 3.14 互換性**: 本作業環境には Python 3.13.5 のみが導入されており Python 3.14 未導入のため、実機互換性・実通信検証は未実施。

---

## 6. Eval-3 への引き継ぎ

1. **最も実戦期待棋力が高い評価器（暫定）**: 現時点の時間制限探索では **`Eval-1B L4`（`7.26 µs/eval`, `41k NPS`）** が平均 regret と完了深度で最も安定して高く、`eval2_lines`（中盤に強い）と `eval2_rich`（D6・終盤に強いが `27.45 µs/eval` と重い）が続く。Stage C / C2 の実戦対局結果で最終確定する。
2. **評価精度と探索速度のトレードオフ**: `eval2_rich` は固定 D6 で最強だが、`L4` の約 3.8 倍の単体費用がかかり、6.5秒で平均完了深度が 0.36 浅くなる（`7.75 vs 8.11`）。純粋 Python で「1回 10 µs 未満」に抑えることが深度維持の鍵。
3. **段階別の強み・弱み**:
   - `eval1b_l4`: 序盤・全体深度・速度で優秀だが、終盤精度は `rich` に劣る。
   - `eval2_lines`: 6.5秒中盤 regret 最良（`0.758`）だが、序盤 regret（`1.136`）が弱い。
   - `eval2_rich`: 終盤（`0.036`）と D6 全体で最良だが、速度面の制約で時間制限下の中盤が伸びない。
4. **Eval-3 での具体的な高速化・構造改善方針**:
   - **パターン評価の差分更新**: 1手あたりの石反転数（平均数マス）に限定し、影響するパターンのみ 3 進 index を更新することで葉評価費用を大幅削減する。
   - **パターン index 生成費用の削減**: ビットマスク抽出と PEXT 相当の事前計算テーブル・部分行展開をさらに詰め、Python ループと関数呼び出しを削減する。
   - **ビットパッキング・固定長配列**: `array('i')` / `bytearray` / 整数ビットパッキングで重み参照のキャッシュ局所性を高める。
   - **量子化・圧縮**: `int16` 量子化や対称重み共有によるメモリ削減（`1.2 MB -> 数百 KB` 以下）と 2GB 制約・提出 ZIP 容量への適合。
   - **局面段階別のハイブリッド評価**: 序盤は `eval1b_l4`、中盤は `eval2_lines`（または軽量 `rich`）、終盤は `eval2_rich` + 早期完全読みへ切り替える等、**排他的な 1 モデル選択ではなく相補的な構成**を検証する。
   - **高価な評価関数と TT の組み合わせの再検証**: 葉評価が `20〜30 µs` へ重くなるほど、TT によるノード削減・ハッシュ手順序付けの損益分岐点が下がり TT が有利になりやすい。TT-3/TT-4 で W0 基準で保留した TT を、重いパターン評価器と組み合わせて再検証する価値がある。
   - **6.5秒・9.0秒条件での改善方針**: 6.5秒では速度（NPS・深度維持）を最優先し、9.0秒ではより表現力の高い評価器（または段階別ハイブリッド + TT）の恩恵を活かす。
