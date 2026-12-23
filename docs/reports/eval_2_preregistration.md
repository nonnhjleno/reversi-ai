# Eval-2 事前登録（Stage A: 大規模パターン学習・候補選定）

この文書は、Eval-2の本実験開始前に実験条件・データ分割・保護対局除外・モデル候補・学習パラメータ・停止条件・計算予算を固定する事前登録である。実験結果を見た後に条件を変更する場合は、別の登録文書と別Stage IDを付与する。

## 1. 実験識別と固定資産ハッシュ

- **Stage ID**: `eval-2-stage-a-learning-20261223-01`
- **基準ソース**: `research/eval-2`（起動時に `source-manifest.json` へ全登録ソースのSHA-256を記録し、再開時に一致を検証する）
- **教師台帳（読み取り専用）**: `../eval-1b/research_data/eval-1b/dataset.sqlite3`
  - SHA-256: `1d56ea5a8641318962d91e5a281abc834a55a8ed1fac12926c43fa7b3b57fb6a`
- **保護資産（読み取り専用）**:
  - `../eval-1b/research_data/eval-1b/exploration/population.json`（SHA-256: `eab0cfe524d5fd65997680ed9ee53ff5b18ca17cf8b73ba8bb61db7229950374`）
  - `../game-analysis-1/evaluation_results/game-analysis-1/20261219-01/regression_benchmark.json`（SHA-256: `4a48a874c0a15c495492d5573129f60d9ba4fd1cb138b289a2f69f1e939446c1`）
- **保護対局**: 上記資産から抽出した **145対局**（`tools.eval_2_protect.collect_protected_games`）をtrain・validationの学習および候補選定から対局単位で完全除外する。
- **使用禁止データ**: Eval-1/Eval-1B `test` 分割（50,851局面）、正式独立評価資産、保護対局145件。

## 2. データ分割・順序・教師条件

- **教師条件**: Egaroucid 7.8.2 `level 5` の全合法手候補（`dataset.sqlite3` 保存済み、103,808局面・level組の合法手監査済み）。
- **train**: `cohort.split = 'train'` の `seq` 昇順で保護対局を除外した最大 **101,066局面**（25,607対局、除外18局面、漏洩0）。
- **validation**: `cohort.split = 'validation'` の `seq` 昇順で保護対局を除外した **2,211局面**（1,572対局、除外2,417局面、漏洩0）。
- **順序・seed**: 台帳の確定 `cohort.seq` 昇順（決定的）。ランダムサンプリングは使用しない。
- **学習規模段階**: `4096`, `16384`, `50000`, `101066`（入れ子プレフィックス）。

## 3. 比較候補（パターン構成・段階処理・目的関数）

全候補で `anchors = (16, 36, 52)`（3段階）、固定小数点量子化 `scale = 100000` を共通とする。

### パターン集合

1. `initial4`: 既存 `INITIAL_PATTERNS`（`line4`, `edge8`, `diagonal8`, `corner3x3`、1段階32,886列、3段階98,658列）
2. `edge_corner`:
   - `edge10_2x`（辺8マス + X-square 2マス、計10マス、59,049列）
   - `corner2x5`（隅2×5、計10マス、59,049列）
   - `diagonal8`（対角線8マス、6,561列）
   - 1段階合計124,659列、3段階373,977列
3. `lines_diags`:
   - `INITIAL_PATTERNS`（`line4`, `edge8`, `diagonal8`, `corner3x3`）
   - `line8_row2`（2行目8マス、6,561列）
   - `diag6`（6マス対角線、729列）
   - 1段階合計40,176列、3段階120,528列

### 候補一覧（6候補 / 規模ごと）

| 候補ID | パターン集合 | 段階処理 | 目的関数 | `mix` | 選定指標 | `rate` | `momentum` | `alpha` |
|---|---|---|---|---:|---|---:|---:|---:|
| `init4_step_reg` | `initial4` | `step` | `regression` | 0.0 | `rmse` | 0.10 | 0.85 | 0.001 |
| `init4_lin_reg` | `initial4` | `linear` | `regression` | 0.0 | `rmse` | 0.10 | 0.85 | 0.001 |
| `init4_lin_joint` | `initial4` | `linear` | `joint` | 0.5 | `rank_loss` | 0.05 | 0.85 | 0.001 |
| `edge_lin_reg` | `edge_corner` | `linear` | `regression` | 0.0 | `rmse` | 0.10 | 0.85 | 0.001 |
| `edge_lin_joint` | `edge_corner` | `linear` | `joint` | 0.5 | `rank_loss` | 0.05 | 0.85 | 0.001 |
| `lines_lin_reg` | `lines_diags` | `linear` | `regression` | 0.0 | `rmse` | 0.10 | 0.85 | 0.001 |

共通学習パラメータ: `epochs = 300`, `patience = 30`, `min_delta = 0.0001`, `temperature = 2.0`, `max_pairs = 5000000`。

## 4. 評価指標・停止条件・計算予算・再試行条件

- **記録指標**: `rmse`, `mae`, `parent_rmse`, `parent_mae`, `spearman`, `position_spearman`, `regret`, `top1_accuracy`, `rank_loss`（`joint`候補）, `unseen_rate`（未学習パターン列率）, `quantization_error`, `fit_seconds`。
- **選定基準**: 同一規模内の候補選定および規模間の進捗確認では、`validation regret`（主指標、小さいほど良）と `validation top1_accuracy`・`validation rmse` を併用して記録する。
- **規模進行・停止条件**:
  - 各規模（`4096 -> 16384 -> 50000 -> 101066`）の全6候補が完了するごとにステージ境界の要約を保存する。
  - `101066`（既存level 5ラベル上限）の全候補完了をもって `review` へ到達し正常停止する。
  - 既存データの10万局面を超えるデータ増量（250,000〜1,000,000以上）は、本Stageの学習曲線・未学習パターン率を確認した後に別Stageとして事前登録する。
- **最大計算予算・資源監視**:
  - 合計wall-clock上限: 21,600秒（6時間）
  - バッテリー監視: AC電源必須（`battery_stop_percent = 20` かつ AC切断で安全停止 `Hold`）
  - 空きメモリ下限: 2 GiB未満で安全停止
  - 空きディスク下限: 8 GiB未満で安全停止
- **再開・再試行条件**:
  - `pause.request` 検知、資源停止、またはプロセス中断時は、完了済みチェックポイント（`checkpoints/stage-<size>-<candidate>.json` と `.model.json`）を保存した状態で停止する。
  - `resume` 時は `source-manifest.json`、登録設定ハッシュ、台帳SHA-256、および完了済み成果ファイルのSHA-256を照合し、一致したものだけを再利用して未完了候補・未完了規模から再開する。不一致・破損・SQLite sidecar検出時は再利用せず即停止する。

## 5. 後続Stage（Stage B: 探索検証、Stage C: 開発用対局）の基準枠組み

Stage A完了後、速度・精度の両面で有望な候補（および比較元 `W0`, `W0+s5`, `Eval-1 L3`, `Eval-1B L4`）について、別途定量登録して以下を実施する。

- **探索設定**: TT無効、`adap-d3-ekh-m1`、Bitboard、Alpha-Beta、1ワーカー。
- **開発探索集合**: 固定深度200局面以上、6.5秒探索144局面以上、9秒探索144局面以上、Game Analysis回帰、独立終盤oracle。序盤・中盤・終盤を分離して集計する。
- **開発用対局**: 同一開局の先後交換・同一時間契約で 6.5秒（20ペア40局）・9秒（20ペア40局）を実施する。正式独立評価は本計画の範囲外とする。
