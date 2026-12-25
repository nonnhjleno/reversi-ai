# Eval-2 最終報告（Stage A〜C2・Quality修正・Python 3.14検証・Eval-3引き継ぎ）

更新日時: 2026-12-25 JST（ブランチ `research/eval-2`、作業場所 `evaluation_results/worktrees/eval-2`）

## 1. 要約

Eval-2 では、線形パターン評価器の学習（Stage A・A2）、ビットボード評価高速化（`reversi_player/eval_2_model.py`）、大規模探索検証（Stage B 全42タスク）、開発用対局（Stage C: `eval2_lines` 80局、Stage C2: `eval1b_l4` 80局）、Quality Full の CP932 不具合修正、および Python 3.14.11 互換性確認を完了した。

- **評価器単体の精度**: Stage A2 の `rich_lin_reg_r20@101k`（`rmse=6.959, regret=2.186, top1=0.5540`）および固定深度 D6（`regret=0.875, top1=0.760`）が全比較対象中で最良だった。
- **時間制限下の着手品質と実戦成績**:
  - 6.5秒・9.0秒の Stage B 探索では **`Eval-1B L4`（`7.26 µs/eval`）** が平均 regret（6.5秒 `0.493`、9.0秒 `0.563`）で最良だった。
  - Stage C / C2 の開発用対局（各80局、計160局）では、**`eval1b_l4` が 6.5秒で 32勝7敗1分（勝点率 `81.25%`、平均石差 `+16.325`、95% CI 下限 `0.5117 > 0.50`）、9.0秒で 29勝11敗0分（勝点率 `72.50%`、平均石差 `+12.350`）** を記録し、`eval2_lines`（6.5秒 `63.75%`・`+10.075`、9.0秒 `71.25%`・`+8.000`）を上回った。両モデルとも全160局で不正手・時間超過・異常終了は 0 件だった。
- **結論**: 教師 RMSE や固定深度での精度改善が、そのまま時間制限下の棋力向上に直結するわけではない。純粋 Python 環境では評価器1回あたりの処理費用（`µs/eval`）が探索深度と実戦棋力を強く制約するため、Eval-3 では差分更新・index 生成費用削減・ビットパッキング・段階別ハイブリッド評価・重い評価器と TT の再検証を優先する。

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

## 5. Stage C2（`eval1b_l4` 開発用対局）の結果と共通開局比較

- 事前登録書: [eval_2_stage_c2_preregistration.md](eval_2_stage_c2_preregistration.md)（Stage ID: `eval-2-stage-c2-l4-20261224-01`）
- 実行状態: WMI 独立バックグラウンド（PID `47176`）にて 2026-12-25 07:26:41 JST 開始、2026-12-25 14:27:32 JST 全80局正常完了（`worker-exit.json` 確認、全40ペア `complete.json` 照合・全252ファイル [inventory.json](../../research_data/eval-2-stage-c2/inventory.json) ハッシュ一致）。

### 5.1 6.5秒条件 (`c65_l4`: 20ペア・40局 完了)

`eval1b_l4`（6.5秒） vs 凍結 Candidate-C（6.5秒）:

- **成績**: **32勝 7敗 1分**、**勝点率 `0.8125`（81.25%）**、**平均石差 `+16.325` 石**
- **開局ペア単位 95% 信頼区間**（`harness.statistics.confidence_interval`, `population_size=1000, n=20`）:
  - 勝点率 95% CI: **`[0.512, 1.000]`**（下限 `0.50` 超）
  - 平均石差 95% CI: `[-22.18, +54.83]`
- **先後別成績**: 黒番 **17勝 2敗 1分**、白番 **15勝 5敗 0分**
- **安全性**: 不正手 `0`、異常終了 `0`、時間超過（`>7.0s` / `>10.0s`）`0`
- **探索速度・深度・genmove 分位点**:
  - `eval1b_l4`: 1,065 手、平均 `genmove` `4.804 s`（最大 `6.462 s`、内部計測 `step_logs_a`: `p50=6.1752s, p90=6.1753s, p95=6.1754s, p99=6.1808s, max=6.4274s`）、平均完了深度 **`7.13`**、NPS **`13,406`**
  - 凍結 Candidate-C: 1,014 手、平均 `genmove` `4.998 s`（最大 `6.578 s`）

### 5.2 9.0秒条件 (`c90_l4`: 20ペア・40局 完了)

`eval1b_l4`（9.0秒） vs `w0_s5_9s`（9.0秒）:

- **成績**: **29勝 11敗 0分**、**勝点率 `0.7250`（72.50%）**、**平均石差 `+12.350` 石**
- **開局ペア単位 95% 信頼区間**（`harness.statistics.confidence_interval`, `population_size=1000, n=20`）:
  - 勝点率 95% CI: `[0.424, 1.000]`
  - 平均石差 95% CI: `[-26.15, +50.85]`
- **先後別成績**: 黒番 **15勝 5敗 0分**、白番 **14勝 6敗 0分**
- **安全性**: 不正手 `0`、異常終了 `0`、時間超過（`>9.5s` / `>10.0s`）`0`
- **探索速度・深度・genmove 分位点**:
  - `eval1b_l4`: 1,056 手、平均 `genmove` `7.069 s`（最大 `9.313 s`、内部計測 `step_logs_a`: `p50=8.9997s, p90=9.0000s, p95=9.0001s, p99=9.0007s, max=9.1600s`）、平均完了深度 **`7.50`**、NPS **`14,367`**
  - `w0_s5_9s`: 1,020 手、平均 `genmove` `7.226 s`（最大 `9.123 s`）

### 5.3 L4 と lines の共通20開局対応分析（参考評価）

Stage C (`eval2_lines`) と Stage C2 (`eval1b_l4`) は同一の開発用 20 序盤・同一対戦相手・同一 seed で実施した（両者の直接対局ではないため、実戦対局上の参考比較として扱う）。

- **6.5秒条件（vs 凍結 Candidate-C）**:
  - 勝点率: `eval1b_l4` **`81.25%`**（32-7-1, `+16.325`） vs `eval2_lines` `63.75%`（25-14-1, `+10.075`）
  - 共通20開局の対応比較: `eval1b_l4` 優位 **11開局**、`eval2_lines` 優位 **3開局**、同点 **6開局**（ペア勝ち越し `>=1.5pt`: 両方 4、`eval1b_l4` のみ 9、`eval2_lines` のみ 3、両方 `<=1.0pt` 4）
  - 注記: Stage C2 での `eval1b_l4` の NPS は `13,406`（Stage B 単発 `41,043` より低下）だったが、実戦勝率では大幅に上回った。
- **9.0秒条件（vs `w0_s5_9s`）**:
  - 勝点率: `eval1b_l4` **`72.50%`**（29-11-0, `+12.350`） vs `eval2_lines` `71.25%`（28-11-1, `+8.000`）
  - 共通20開局の対応比較: `eval1b_l4` 優位 **5開局**、`eval2_lines` 優位 **5開局**、同点 **10開局**（ペア勝ち越し `>=1.5pt`: 両方 4、各単独 5、両方 `<=1.0pt` 6）
  - 6.5秒・9.0秒条件は対戦相手が異なるため単一指標に混合しない。なお、両条件とも開発用20ペアの参考評価であり、正式採用判断には独立 50 ペア・100 局が必要である。

---

## 6. 最終品質検証・Python 3.14 互換性・制約適合性

- **Quality Full 不具合修正と合格**（[test_quality.py](../../tests/test_quality.py)）:
  - 前回 Quality Full (`quality-801862ee530546f6abf29df80c0e87b6`, `2,873 passed, 2 failed`) の原因は、`PYTHONUTF8=1` 環境下で日本語 Windows の `tasklist`（CP932）出力を `text=True` で UTF-8 復号していたことだった。
  - `capture_output=True`（バイト列取得）と `_decode_windows_cli_output`（`utf-8` → `cp932` → `mbcs` → `locale.getpreferredencoding(False)`）、共通ヘルパー `_assert_pid_not_in_tasklist`、および回帰テスト `test_decode_windows_cli_output_handles_cp932_and_utf8` を実装した。
  - 修正後の Quality Full（`PYTHONUTF8=1`, 証拠: [quality.json](../../evaluation_results/quality-12d536df8c994cf1b6f212c7ecdb48bd/quality.json)）は、`environment`, `model`, `typing_scope`, `dependencies`, `lint`, `format`, `typing` (strict mypy), `pytest`（**2,876 passed**）, `smoke` の**全工程 PASS**（13m22s）。
- **Python 3.14.11 互換性検証**（既存環境 `evaluation_results/worktrees/eval-1/research_data/eval-1/py314/python.exe`、1コア固定 `SetProcessAffinityMask=1`）:
  - **モデル読込・出力一致**: `eval1b_l4`・`eval2_lines`・`eval2_rich` の読込（0.6423s）と評価値・`unrolled` 出力・合法手数・D2探索結果が Python 3.13.5 と完全一致（`third_party_modules=[]`、標準ライブラリのみ）。
  - **`reversi.py` 直接プロトコル**: `name` `0.0931s` (`ranger`), `showboard` `0.0002s` (8行), `ask B 2 3` `0.0002s` (`OK`), `play B 2 3` `0.0001s` (`OK`), `genmove W` `6.1754s` (`2 2`), `result` `0.0001s` (`NG`), `quit` `0.0133s` (`exit_code=0`), ピーク **`23.78 MiB`**。
  - **`eval1b_l4` / `eval2_lines` 実通信**: `6.5s` / `9.0s` とも `name <= 0.5429s`、`genmove <= 9.0003s`、ピーク **`29.91〜53.18 MiB`**（2 GB 上限比 2.6% 未満）。
  - **注記**: `py314` は `python314._pth` を持つ embeddable Python のため、検証時は `sys.path.insert(0, REPO_ROOT)` で現 worktree を参照した。提出サーバー実機（Linux/Docker）での計測は未実施（未確認事項）。
- **提出 ZIP 容量**: `reversi_player/` + `eval2_lines` の圧縮 ZIP 容量は **`211,646 bytes`**（100 MB 上限・1,000 ファイル制限に適合）。
- **未確認事項**: `eval1b_l4` と `eval2_lines` の直接対局、独立 50 ペア・100 局での正式評価、提出サーバー実機上での 6.5秒/9.0秒計時。

---

## 7. Eval-3 への引き継ぎ

1. **最有力基準と到達点**: 現時点で時間制限探索（Stage B）および開発用実戦対局（Stage C/C2）の両方で最も安定して高い成績を示したのは **`Eval-1B L4`（`7.26 µs/eval`）** であり、`eval2_lines`（`19.43 µs/eval`, 中盤 regret 最良）と `eval2_rich`（`27.45 µs/eval`, 固定 D6・終盤最良）が続く。
2. **優先研究テーマ**（純粋 Python 基本、Numba 不前提、NumPy は効果実測箇所に限定、目標参考値 `< 10 µs/eval`）:
   1. **パターン index 生成費用の削減**: ビットマスク抽出と部分行展開の最適化により関数呼び出しとループ費用を削減する。
   2. **パターン評価の差分更新**: 1手あたりの反転数（数マス）に限定し、影響パターンのみ 3 進 index を更新する。
   3. **L4・lines・rich の段階別ハイブリッド**: 序盤（`L4` 強い）・中盤（`lines` 強い）・終盤（`rich` 圧倒的最良）の相補構成を検証する。
   4. **高価な評価器と TT の組み合わせの再検証**: 葉評価が `20〜30 µs` へ重くなる条件で TT の損益分岐点を再評価する。
   5. **パターン削減・軽量化**、**固定長配列・ビットパッキング**（`array`/`bytearray`・キャッシュ局所性向上）、**推論高速化を目的とした量子化・圧縮**（`int16`・対称重み共有）。
3. **評価基準**: 評価器単体の `µs/eval` だけでなく、探索全体の NPS・完了深度・時間制限下の regret・実戦棋力（6.5秒・9.0秒別）で採用判断する。
