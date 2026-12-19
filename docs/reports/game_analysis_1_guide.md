# Game Analysis 1 操作手順書

本書は、Reversi Arena の実戦棋譜 ZIP を取り込み、局面復元・Critical 局面抽出・参照探索・候補比較・開発用回帰ベンチマーク検証までを実行するための操作手順をまとめたものである。対象コードは `tools/game_analysis*.py`、契約テストは `tests/test_game_analysis.py` である。

> [!WARNING]
> **非公開棋譜の Git 登録禁止**
> 共有データ置場 `research_data/arena/` は本作業時点の `.gitignore` に記載されていない。メインリポジトリルートで `git add -A` や `git add .` を実行すると原本 ZIP や正規化棋譜がステージされるおそれがあるため、コミット対象ファイルは必ず明示指定する。

## 1. モジュール構成と責務

| モジュール | 主な責務 |
|---|---|
| `tools/game_analysis_store.py` | 共有データ置場（既定: リポジトリルートの `research_data/arena/`）の 4 領域（`raw/`, `normalized/`, `index/`, `quarantine/`）と原子的 JSON 入出力、SHA-256 算出 |
| `tools/game_analysis_sgf.py` | 単一分岐なし SGF の解析、manifest との照合、`harness.referee` による合法性・交互手番・パス・終局検証と正規化棋譜生成 |
| `tools/game_analysis_analysis.py` | D4 対称キー算出、Critical 候補局面抽出、固定深度参照探索・終盤独立 oracle 検証、A〜F 敗因仮説分類、中断・再開付きランナー、回帰ベンチマーク生成・検証 |
| `tools/game_analysis_compare.py` | 既存 Ranger 探索（`timed_search.search_iterative` + `manual_evaluation` + `bitboard`）による時間予算付き候補比較（`compare`）と回帰ベンチマーク検証（`verify`） |
| `tools/game_analysis.py` | `ingest` / `extract` / `analyze` / `benchmark` の CLI 入口 |

座標規約は `rows[y][x]`（`x`: 列、`y`: 行、左上 `(0, 0)`）であり、SGF の 2 文字座標 `xy`（`a` が 0）を `[x, y]`、パスを `None` として扱う。

## 2. 前提環境

- 実行 Python は Windows の `.venv\Scripts\python.exe`（PID 契約未対応）ではなく、**直接 CPython** を使用する。本環境では `C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe`。
- 実行コマンドはリポジトリルート（または対象 worktree ルート）基準とする。
- 環境変数 `REVERSI_GAME_DATA_ROOT` が未設定の場合、`tools/game_analysis_store.py` は worktree から実行しても親リポジトリルートの `research_data/arena/` を自動的に参照する。
- 原証拠を保護するため、各実行には新規のランディレクトリ（例: `evaluation_results/game-analysis-1/YYYYMMDD-NN/`）を指定し、既存の結果や `receipts/` を削除・上書きしない。

## 3. 基本ワークフロー

### 3.1 SGF ZIP の取り込み・重複検査（`ingest`）

```powershell
$PY = "C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe"
& $PY -B -m tools.game_analysis ingest "path\to\ranger-sgf-version-X.zip"
```

- 既定の保存先は `research_data/arena/`（別置場を使う場合は `--data-root <path>`）。
- 同一バイト列の ZIP が既に `index/zip-catalog.json` にあれば再処理せず `reused: true` を返す。同名で異なる内容の ZIP は原本保護のためエラーとする。
- 破損 SGF、manifest 不一致（`moves` はパスを除く着手数、`passes` はパス数で照合）、未完了対局、欠落メンバーは正規化せず `quarantine/<generation>/` に隔離し、`index/diagnostics.json` へ記録する。
- 同一 SGF SHA-256 の重複は `index/duplicates.json`、同一 `game_key` の正規化内容不一致は `index/conflicts.json` に記録する。
- `level0` / `level1` との対局は `analysis_eligible: false`（除外理由 `baseline_level_0_or_1`）として保存される。

### 3.2 局面復元・合法性検証・Critical 局面抽出（`extract`）

```powershell
& $PY -B -m tools.game_analysis extract --generation version-6 --output "evaluation_results/game-analysis-1/<run-id>"
```

- `--generation` を省略すると共有データ置場の全世代を対象とする。
- 除外対局（`level0` / `level1`）も含める場合だけ `--all-games` を付ける。
- 既存の `analysis.json` がある場合は `--analysis <path>` を渡すと、`reference_mismatch`・`large_regret`・`evaluation_swing`・`exact_wdl_loss`・`endgame_advantage_flip` の抽出理由を付加できる。
- 全対象棋譜を `harness.referee` で初期局面から再生して合法性・終局性を再検証し、`extracted_positions.json` と `extracted_positions.md` を保存する。

### 3.3 参照探索・終盤 oracle・敗因仮説分析（`analyze`）

```powershell
& $PY -B -m tools.game_analysis analyze `
  "evaluation_results/game-analysis-1/<run-id>/extracted_positions.json" `
  --depth 4 --exact-max-empties 6 --exact-max-nodes 1500000 --exact-max-seconds 10.0 `
  --output "evaluation_results/game-analysis-1/<run-id>"
```

- 中断した実行を再開する場合は `--resume` を付ける。
- 再開時には `condition_sha256`、`schedule_sha256`、`scheduled` の一致を検査し、条件や局面列が異なる誤再開を拒否する。
- 局面別 `receipts/receipt-<hash>.json` には `game_key` と `ply` が含まれ、別対局の同一局面メタデータ混同を防ぐ。
- 出力は `analysis.json`、`analysis.md`、`state.json`、`receipts/`。

### 3.4 開発用回帰ベンチマーク生成（`benchmark`）

```powershell
& $PY -B -m tools.game_analysis benchmark `
  "evaluation_results/game-analysis-1/<run-id>/analysis.json" `
  --output-dir "evaluation_results/game-analysis-1/<run-id>" `
  --max-per-game 1
```

- D4 対称キーで重複を排除し、同一対局から最大 `--max-per-game` 局面だけを採用する。
- 強敵ラベルを付ける場合は `--strong-opponent <name>` を繰り返し指定する。
- 出力 `regression_benchmark.json` / `.md` は `dataset_role: "development_regression"`、`formal_independent_evaluation: false` であり、正式独立評価とは明確に分離する。

### 3.5 既存 Ranger との候補比較（`compare`）

```powershell
& $PY -B -m tools.game_analysis_compare compare `
  "evaluation_results/game-analysis-1/<new-run-id>/compare_sample.json" `
  --ordering static --ordering adap-d3-ekh-m1 `
  --budget-seconds 1.0 `
  --output-dir "evaluation_results/game-analysis-1/<new-run-id>/compare-1s"
```

- 入力 JSON は `rows` / `candidates` / `positions` キーまたは局面リストを受け付ける。
- 内部では `timed_search.search_iterative`（Bitboard・`manual-mobility` 評価）を実行する。
- `--budget-seconds` の許容範囲は `0.001`〜`6.5` 秒。`6.5` を指定したときは内部 `limit_ns=None` で探索する実装になっているため、厳密な時間打切りを確認したい場合は `6.5` 未満（例: `1.0` や `6.4`）を指定する。
- 出力 `candidate_comparisons.json` には候補別結果と、比較結果を反映した A〜F 敗因仮説が入る。

### 3.6 回帰ベンチマーク検証（`verify`）

```powershell
& $PY -B -m tools.game_analysis_compare verify `
  "evaluation_results/game-analysis-1/<run-id>/regression_benchmark.json" `
  --ordering adap-d3-ekh-m1 --label ranger-adap-1s `
  --budget-seconds 1.0 `
  --output-dir "evaluation_results/game-analysis-1/<new-run-id>/verify-1s"
```

- 改善・退行・不変・未確定、時間違反、プロトコル失敗、参照一致率を集計し、`regression_verify.json` と `regression_verify.md` を出力する。

## 4. 複数世代の扱いと現在の制約

- `extract --generation <server_generation>` により特定世代を切り出して解析・ベンチマーク生成できる。
- 現時点（2026-12-19）で `research_data/arena/` に取り込み済みなのは `version-6`（76 局）の 1 世代のみであり、**2 世代以上を自動差分比較する専用 CLI サブコマンドは未実装**である。
- 新世代 ZIP を追加する際は、同じ `research_data/arena/` へ `ingest` し、世代別に `extract` / `analyze` したうえで、同じ条件 ID・`source_sha256`・評価尺度（終局ボーナス込みを分離）を揃えて比較する。

## 5. 結果解釈上の注意

- **有限深度参照の限界**: 固定深度 4 の参照探索は条件付きの推定値であり、真の最善手や実戦の敗着を確定しない。深い読みや完全読みで評価が逆転する場合がある。
- **Regret 尺度の混在**: 終局ボーナス（絶対値 1,000 以上）を含む値と通常評価値が混在する。集計時は必ず両者を分離し、最大値だけで敗着を判断しない。
- **D4 対称重複**: 実戦棋譜は同じ進行や対称局面を多数含むため、集計やベンチマークでは `symmetry_key` と `game_key` の依存関係に注意する。
- **敗因仮説 A〜F**: `hypothesis_only: true`・`causal_claim: false` であり、単一対局・単一探索から因果を断定しない。また現行 `classify_position` では、同一完了深度で候補間ノード数が異なれば（優劣の向きによらず）カテゴリ C が `supported_by_comparison` になるため、必ず `nodes` の数値を確認する。
- **ベンチマークの対象手番**: `build_regression_benchmark` は Ranger 手番と相手手番の双方を採用する。Ranger 自身の判断を調べるときは `turn == ranger_color` で絞って解釈する。

## 6. テストと品質ゲート

```powershell
# 契約テストのみ（開発中）
& $PY -B -m pytest -q tests/test_game_analysis.py

# 正式品質ゲート（ソース・pyproject.toml を変更した場合）
& $PY -B tools/quality.py
```

- 品質ゲート実行時は `quality.json` の `source_hashes` / `source_hashes_end` と現行ファイル SHA-256 の一致を確認する。
- ソース変更を伴わない文書追加だけであれば、既存の合格済み Quality Full を不必要に再実行しない。
