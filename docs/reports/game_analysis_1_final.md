# Game Analysis 1 最終報告書

- 作成日: 2026-12-19
- 対象ブランチ: `research/game-analysis-1`
- 作業 worktree: `evaluation_results/worktrees/game-analysis-1`
- 位置づけ: 開発用解析基盤の実装・実データ検証・品質ゲート確認の完了報告（正式独立評価・提出版採用判断・`main` 統合・push・Candidate-C 変更は未実施）
- 初期報告: [game_analysis_1_initial.md](game_analysis_1_initial.md)
- 操作手順書: [game_analysis_1_guide.md](game_analysis_1_guide.md)

## 1. 結論と完了状態

中断時点から Quality Full 2 回目の状態復元を実施し、全 11 必須工程が既に **PASS**（現在のソース 158 ファイルと不一致 0 件）で完了していることを確認した。さらに未完了だった既存 Ranger 探索との実データ結合検証（`verify-1s` および `compare-1s`）、データ整合性検証、操作手順書、および本最終報告書を完了した。

| 工程 | 状態 | 根拠・備考 |
|---|---|---|
| SGF 取り込み・重複検査 | 完了 | `research_data/arena/` に原本 ZIP（SHA-256 一致）を取込。76 局正規化、重複 0・隔離 0・競合 0 |
| 局面復元・合法性検証 | 完了 | 全 76 局の正規化ファイル存在・索引 SHA-256 一致を確認。`extract` で 56 局・3,424 局面再生し診断 0 |
| Critical 局面抽出 | 完了 | `20261219-01/extracted_positions.json`（1,311 局面、ユニーク D4 対称キー 732） |
| 参照探索・敗着候補分析 | 完了 | `20261219-01/analysis.json`・`receipts/` 1,311 件完了、エラー 0、`source_sha256` 差分 0 |
| 世代間比較 | 一部未実施 | `extract --generation` は実装済みだが、投入済みは `version-6`（76 局）の 1 世代のみ。複数世代の自動差分比較 CLI は未実装 |
| 回帰ベンチマーク生成 | 完了 | `20261219-01/regression_benchmark.json`（56 局面、D4 重複排除・1 対局最大 1 局面） |
| 実データ結合検証（Ranger） | 完了 | `20261219-02/verify-1s`（56 局面、1.0 秒）・`compare-1s`（12 局面、1.0 秒）とも終了コード 0・時間違反 0・プロトコル失敗 0 |
| 操作手順書 | 完了 | [game_analysis_1_guide.md](game_analysis_1_guide.md) |
| 最終報告書 | 完了 | 本書 |
| Quality Full | 完了（PASS） | `quality-be1bf89bf3594d8da17a5fc7658c3b85/quality.json`（再実行なし） |
| 原証拠・品質証拠保全 | 完了 | `20261219-01/` 無変更保全、新規結合検証は `20261219-02/` に分離保存 |
| Git コミット | 完了 | 日本語コミット `149e56d` を `research/game-analysis-1` に記録済み（`main` 統合・push なし）。本行はコミット後に更新した |

## 2. 中断復旧と Quality Full 状態復元

### 2.1 Quality Full 1 回目（失敗記録・保全済み）

- 実行記録: `evaluation_results/game-analysis-1/20261219-01/quality-full.log` / `quality-full-exit.txt`（`1`）
- 品質 JSON: `evaluation_results/quality-0b5f9e01498e422d9b38cd4b33747d77/quality.json`
- 原因: `.venv\Scripts\python.exe` で起動したため `environment` ステップが「venvランチャーはPID契約未対応。直接CPythonで実行する」「開発依存が未導入: PyYAML, numpy」で失敗し、後続の `dependencies`〜`smoke` が未実行となった。コード不具合ではない。

### 2.2 Quality Full 2 回目（PASS・現行ソース一致）

- 実行記録: `evaluation_results/game-analysis-1/20261219-01/quality-full-2.log` / `quality-full-2-exit.txt`（`0`、2026-12-19 08:34:50）
- 品質 JSON: `evaluation_results/quality-be1bf89bf3594d8da17a5fc7658c3b85/quality.json`
- 実行 Python: `C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe`（Python 3.13.5、Windows 11）
- `source_hashes == source_hashes_end`: `true`（158 ファイル）
- 現行 worktree ソースとの不一致: **0 件**
- 必須工程の再実行判定: ソース・`pyproject.toml` を一切変更していないため、契約に従い再実行せず本証拠を採用した。

| ステップ | 結果 | 終了コード | 所要秒 | 備考 |
|---|---|---:|---:|---|
| environment | PASS | 0 | 0.10 | 直接 CPython 確認 |
| model | PASS | 0 | 0.51 | モデル照合 |
| typing_scope | PASS | 0 | 0.08 | strict 対象確認 |
| dependencies | PASS | 0 | 2.80 | `pip check` |
| lint | PASS | 0 | 0.61 | `ruff check .` |
| format | PASS | 0 | 0.52 | `ruff format --check .` |
| typing | PASS | 0 | 25.55 | `mypy` strict |
| pytest | PASS | 0 | 2911.48 | **2,695 passed, 0 failed, 0 errors, 0 skipped**（JUnit 確認済み） |
| smoke | PASS | 0 | 46.25 | **1 passed, 2,694 deselected**（JUnit 確認済み） |
| snapshot | PASS | 0 | 0.22 | 状態保全 |
| evidence | PASS | 0 | 1.46 | 証拠整合確認 |

## 3. 実装範囲と初期修正

今回の `research/game-analysis-1` に含まれる実装・設定ファイルは次のとおり（`pyproject.toml` の strict 型検査対象へ 5 モジュールを登録済み）。

- `tools/game_analysis_store.py`: 共有データ置場 `research_data/arena/` と原子的 JSON 入出力
- `tools/game_analysis_sgf.py`: SGF 解析・manifest 照合・`harness.referee` による局面復元と合法性検証
- `tools/game_analysis_analysis.py`: D4 対称キー、Critical 抽出、固定深度参照探索・終盤 oracle、A〜F 仮説分類、中断・再開ランナー、回帰ベンチマーク生成・検証
- `tools/game_analysis_compare.py`: 既存 Ranger 探索との時間予算付き比較（`compare`）と回帰ベンチマーク検証（`verify`）
- `tools/game_analysis.py`: `ingest` / `extract` / `analyze` / `benchmark` CLI
- `tests/test_game_analysis.py`: 上記機能の契約・回帰テスト

初期実装時の重要修正（詳細は [game_analysis_1_initial.md](game_analysis_1_initial.md)）:

1. manifest の `moves` はパスを除く着手数であるため、`tools/game_analysis_sgf.py` の照合を `len(moves) - pass_count` へ修正。
2. `tools/game_analysis_analysis.py` の解析 receipt キーへ `game_key` と `ply` を追加し、別対局間のメタデータ混同を防止。
3. 再開 identity へ `schedule_sha256` を追加し、異なる局面列での誤再開を防止。

## 4. 実データ取り込み・整合性・`version-6` 内統計

### 4.1 原本・正規化データの整合確認

- 原本 ZIP: `research_data/arena/raw/ranger-sgf-version-6-2026-12-18T19-21-14-997Z.zip`（114,844 bytes）
- 原本 SHA-256 照合: `6c5ec31f84e491ff67848915de99f8deb42abfdbe216c7f388ed77837f8db18f`（実ファイルと `index/zip-catalog.json` が一致）
- 正規化棋譜: `research_data/arena/normalized/version-6/game-*.json` 76 件（`index/games.json` との欠落 0、canonical JSON SHA-256 不一致 0）
- 重複・競合・隔離: `duplicates: 0`、`conflicts: 0`、`quarantined: 0`
- 診断記録（`index/diagnostics.json`）: 2 件
  - `manifest_skipped_unfinished`: game_id `672`（`ranger (v1)` 対 `level0 (v1)`、取得時点で対局中）
  - `manifest_error`: game_id `542`（一覧と SGF の日付不一致）
- 全 76 局の Ranger ラベルは `ranger (v1)`（`version_id=6`）、終局理由は全件 `no_legal_moves`、日付範囲は `2026-12-18`〜`2026-12-19`。
- 除外対局: 20 局（理由 `baseline_level_0_or_1`、`level0` 11 勝 0 敗・`level1` 9 勝 0 敗）。

### 4.2 対戦相手別・先後別集計（`version-6` 全 76 局）

| 相手（version / version_id） | 勝 | 敗 | 分 | 局数 | 解析対象 |
|---|---:|---:|---:|---:|---|
| Eevee (v2 / id=9) | 3 | 9 | 0 | 12 | 対象 |
| takoyaki (v1 / id=11) | 0 | 8 | 0 | 8 | 対象 |
| ganon_mm (v1 / id=7) | 5 | 4 | 2 | 11 | 対象 |
| YUTA_ZERO_FASTER (v1 / id=13) | 2 | 2 | 0 | 4 | 対象 |
| Oreo (v1 / id=16) | 6 | 1 | 0 | 7 | 対象 |
| IK3 (v1 / id=5) | 2 | 0 | 0 | 2 | 対象 |
| IK3 (v2 / id=15) | 5 | 0 | 0 | 5 | 対象 |
| sample (v4 / id=14) | 6 | 0 | 0 | 6 | 対象 |
| level2 (v1 / id=3) | 1 | 0 | 0 | 1 | 対象 |
| level0 (v1 / id=1) | 11 | 0 | 0 | 11 | 除外 |
| level1 (v1 / id=2) | 9 | 0 | 0 | 9 | 除外 |

- 解析対象 56 局の先後別: 黒番（B）10 勝 14 敗 2 分（26 局）、白番（W）20 勝 10 敗 0 分（30 局）、合計 30 勝 24 敗 2 分。
- 結果種別（全 76 局）: 通常石差終局（`margin`）74 局、引き分け（`draw`）2 局。

## 5. Critical 抽出・参照探索・終盤 oracle（`20261219-01`）

- 条件 ID: `ga-ref-d4-exact6`（固定深度 4、`manual-mobility` 評価、終盤 oracle 上限 6 空きマス・1,500,000 ノード・10 秒）
- ソース照合: `analysis.json` の `condition.source_sha256` と現行ソースの差分 **0 件**
- `receipts/`: 1,311 ファイル（`state.json` の `completed: 1311`・`errors: []` と一致）
- 抽出理由件数（重複あり）: `endgame_position` 959、`corner_taken` 223、`own_mobility_drop` 222、`opponent_took_corner` 216、`frontier_change_large` 179、`opponent_mobility_jump` 67、`opponent_forced_pass` 65、`forced_pass_now` 65
- D4 対称重複の実態: 1,311 行に対しユニーク `symmetry_key` は **732 件**。2 局以上に現れるキーが **309 件**（最大 8 局で同一局面が重複）あり、ベンチマークでの重複排除・1 対局上限制限の必要性を実測で確認した。

### 5.1 参照一致率と Regret 尺度分離

`complete` 1,246 件（残り 65 件は `not_applicable_pass`）の内訳:

- 手番側別参照一致率:
  - Ranger 手番: **421 / 644（65.37%）**（勝局 242/369=65.58%、敗局 167/255=65.49%、引分 12/20=60.00%）
  - 相手手番: **376 / 602（62.46%）**
- Regret 尺度の分離:
  - **通常評価のみ（1,019 件）**: 平均 `0.0100`、中央値 `0.0000`、最大 `0.1100`、`>0`: 445 件、`>=0.05`: 57 件、`>=1.0`: 0 件
  - **終局ボーナス込み（絶対値 1,000 以上を含む、227 件）**: 平均 `18.5915`、中央値 `0.0000`、最大 `1059.7994`、`>0`: 4 件（いずれも `>=1000`）
- 終盤 oracle 検証済み: **381 件**（空きマス別: 1:71, 2:68, 3:61, 4:62, 5:61, 6:58）、`oracle_disagrees`: 0 件、`wdl_loss`: 0 件。
- 尺度混在の代表例: `version-6/307 ply=59` は参照探索 Regret が `1059.7994` だが、終盤 oracle 検証済みで `wdl_loss=None` だった。Regret の絶対値単独で敗着と断定してはならないことが確認された。

## 6. 実データによる既存 Ranger 結合検証（`20261219-02`）

既存原証拠 `20261219-01/` を変更せず、新規ディレクトリ `evaluation_results/game-analysis-1/20261219-02/` に結合検証を保存した。両実行とも `source_sha256` と現行ソースの差分 **0 件**。

### 6.1 回帰ベンチマーク検証（`verify-1s`）

- 対象: `20261219-01/regression_benchmark.json`（56 局面: Ranger 手番 29・相手手番 27、D4 重複排除・1 対局最大 1 局面）
- 候補: `ranger-adap-1s`（`adap-d3-ekh-m1`、Bitboard、`manual-mobility`、時間予算 1.0 秒）
- 実行記録: `20261219-02/verify-1s/`（終了コード `0`、所要 39 秒）

| 指標 | 結果 |
|---|---:|
| ベンチマーク局面数 / 評価可能数 | 56 / 54 |
| 改善（`regret_improved`） | 21（Ranger 8、相手 13） |
| 退行（`regressed`） | 1（Ranger 1） |
| 不変（`unchanged`） | 32（Ranger 20、相手 12） |
| 未確定（`undetermined`） | 2（いずれも強制パス `not_applicable_pass`、`exact=verified`） |
| 参照一致率（評価可能 54 局面） | 20 / 54 = 37.04%（実戦手は 6 / 54 = 11.11%） |
| 完了深度分布（評価可能 54 局面） | d1:1, d2:1, d3:2, d5:3, d6:30, d7:6, d8:5, d9:1, d10:4, d11:1 |
| 最大経過時間 / 時間違反 / プロトコル失敗 | 880.80 ms / 0 / 0 |

- 退行 1 件の詳細: `version-6/606`（`pos-bb8f793fbd91f32b`、Ranger 手番）、実戦手 `4 6`（regret `0.0174`）に対し `ranger-adap-1s`（d=7, 880.3ms）は `7 4`（regret `0.0208`）を選択（いずれも深度 4 参照最善 `3 6` と不一致）。有限時間探索における深度 4 参照値との差であり、真の棋力退行を断定するものではない。
- 評価可能 54 局面のうち `exact=verified` は 7 件（残り 2 件は上記強制パス局面）。

### 6.2 候補探索比較と敗因仮説更新（`compare-1s`）

- 対象: `20261219-02/compare_sample.json`（`analysis.json` から代表 12 局面を抽出）
- 比較候補: `static` vs `adap-d3-ekh-m1`（ともに Bitboard・`manual-mobility`、時間予算 1.0 秒）
- 実行記録: `20261219-02/compare-1s/`（終了コード `0`、時間違反 0、プロトコル失敗 0）

| 種別 | 対局 / ply | 実戦手 | `static`（手 / d / nodes / stop / ms） | `adap-d3-ekh-m1`（手 / d / nodes / stop / ms） |
|---|---|---|---|---|
| `known_blunder_candidate` | 386 / 53 | `[1, 0]` | `[1, 0]` / 8 / 3,046 / terminal / 64.3 | `[1, 0]` / 8 / 3,927 / terminal / 86.6 |
| `terminal_bonus_exact_verified` | 307 / 59 | `[7, 6]` | `[7, 6]` / 6 / 375 / terminal / 6.1 | `[7, 6]` / 6 / 351 / terminal / 5.7 |
| `ranger_top_nonbonus_regret` | 286 / 56 | `[6, 1]` | `[6, 1]` / 5 / 186 / terminal / 3.1 | `[6, 1]` / 5 / 186 / terminal / 4.4 |
| `ranger_top_nonbonus_regret` | 324 / 58 | `[0, 6]` | `[0, 6]` / 5 / 213 / terminal / 4.8 | `[0, 6]` / 5 / 167 / terminal / 3.3 |
| `ranger_top_nonbonus_regret` | 297 / 50 | `[1, 1]` | `[1, 1]` / 10 / 43,525 / time_limit / 880.3 | `[1, 1]` / 11 / 28,741 / terminal / 652.4 |
| `loss_vs_Eevee` | 366 / 49 | `[0, 6]` | `[6, 1]` / 9 / 33,542 / time_limit / 880.6 | `[6, 1]` / 10 / 37,288 / time_limit / 880.5 |
| `loss_vs_Eevee` | 411 / 55 | `[6, 0]` | `[6, 0]` / 6 / 403 / terminal / 7.1 | `[6, 0]` / 6 / 388 / terminal / 6.7 |
| `loss_vs_takoyaki` | 350 / 52 | `[0, 6]` | `[0, 6]` / 9 / 8,682 / terminal / 184.5 | `[0, 6]` / 9 / 11,956 / terminal / 233.8 |
| `loss_vs_takoyaki` | 330 / 56 | `[0, 1]` | `[0, 1]` / 6 / 432 / terminal / 7.1 | `[0, 1]` / 6 / 389 / terminal / 6.3 |
| `endgame_exact_verified` | 332 / 56 | `[1, 1]` | `[1, 1]` / 5 / 195 / terminal / 4.3 | `[1, 1]` / 5 / 169 / terminal / 3.2 |
| `forced_pass` | 307 / 38 | `None` | `None` / 0 / 0 / no_legal_move / 0.0 | `None` / 0 / 0 / no_legal_move / 0.0 |
| `midgame_reference_match` | 337 / 8 | `[5, 3]` | `[5, 3]` / 6 / 26,343 / time_limit / 880.3 | `[5, 3]` / 7 / 27,100 / time_limit / 880.5 |

主な観測知見（因果断定ではない）:

1. 深度 4 で `known_blunder_candidate`（`regret=0.0518`）となっていた `version-6/386 ply=53` は、完全読み（d=8）では両候補とも実戦と同じ `[1, 0]` を選択した。同様に `286/56`・`324/58`・`297/50`・`307/59`・`350/52`・`330/56`・`332/56`・`411/55` でも完全読みで実戦手に一致した。浅い参照探索だけで敗着扱いできない実例である。
2. `version-6/297 ply=50` では `static` が時間打切り（d=10、43,525 ノード、880.3ms）したのに対し、`adap-d3-ekh-m1` は d=11 完全読み（28,741 ノード、652.4ms）を完了した。
3. 敗戦局 `version-6/366 ply=49`（対 Eevee、空き 12）では両候補とも実戦 `[0, 6]` とは異なる `[6, 1]` を選択した（時間打切り下）。今後の詳細検討候補となる。
4. A〜F 仮説分類が比較結果に応じて更新されることを確認した:
   - A（探索深度不足）: `contradicted` 10 / `supported_by_comparison` 1 / `untested` 1
   - B（評価関数）: `contradicted` 6 / `supported_by_comparison` 2 / `untested` 4
   - C（Move Ordering・探索効率）: `supported_by_comparison` 7 / `contradicted` 2 / `untested` 3
   - D（終盤判断）: `contradicted` 6 / `untested` 6
   - E（時間・プロトコル）: `no_evidence` 9 / `suspected_by_observation` 3
   - F（複合・判定不能）: `single_hypothesis_not_causal` 8 / `compound_multiple_hypotheses` 2 / `undetermined_no_supported_hypothesis` 2

## 7. 保全した原証拠・品質証拠

- 共有データ置場（メインリポジトリルート配下、Git 管理外）:
  - `research_data/arena/raw/ranger-sgf-version-6-2026-12-18T19-21-14-997Z.zip`
  - `research_data/arena/normalized/version-6/game-*.json`（76 件）
  - `research_data/arena/index/{zip-catalog,games,duplicates,conflicts,diagnostics}.json`
- 解析・検証証拠（worktree 配下、Git 管理外）:
  - `evaluation_results/game-analysis-1/20261219-01/`（初期抽出・解析・1,311 receipt・ベンチマーク・Quality Full 1/2 回目ログ）
  - `evaluation_results/game-analysis-1/20261219-02/`（`compare_sample.json`・`verify-1s/`・`compare-1s/`）
- 品質ゲート証拠（worktree 配下、Git 管理外）:
  - FAIL（1 回目・venv 起動）: `evaluation_results/quality-0b5f9e01498e422d9b38cd4b33747d77/quality.json`
  - PASS（2 回目・直接 CPython）: `evaluation_results/quality-be1bf89bf3594d8da17a5fc7658c3b85/quality.json`

## 8. 残課題・制約と今後の方針

1. **複数世代間比較は未実施**: `research_data/arena/` に投入済みなのは `version-6` の 1 世代のみであり、2 世代以上を自動比較する専用 CLI も未実装。新世代 ZIP 取得後に `ingest`・同一条件 `extract`/`analyze` を経て比較基盤を拡張する。
2. **`.gitignore` 未記載**: `research_data/` が `.gitignore` に未記載のため、メインルートで `?? research_data/` として表示される。非公開棋譜の誤登録を防ぐため、別作業での `.gitignore` 追記を推奨する。
3. **`compare` の 6.5 秒予算の仕様**: `tools/game_analysis_compare.py` は `budget_seconds >= 6.5` で `limit_ns=None` として実行する。厳密な時間制限付き測定では `6.5` 未満を使うか、将来の改修で明示フラグへ分離する。
4. **仮説 C の判定粒度**: 現行 `classify_position` は同一完了深度で候補間ノード数が異なれば優劣の向きを区別せず `supported_by_comparison` を立てる。読解時は必ず各候補の `nodes` を確認する。
5. **回帰ベンチマークの手番混在**: 56 局面には相手手番 27 局面が含まれる。Ranger の改善・退行を見るときは `turn == ranger_color` での層別確認を併用する。
6. **未実施の正式工程**: 6.5 秒予算での全 56 局面検証、他候補（TT-3 や別評価器）との比較、100 局対戦、正式独立評価、Candidate-C 変更、`main` 統合、push は行っていない。
