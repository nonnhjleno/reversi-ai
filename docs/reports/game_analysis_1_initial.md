# Game Analysis 1 初期取込・解析結果

## 1. 目的と範囲

2026年12月18日に取得されたReversi Arenaの実戦棋譜ZIPを共通データ置場へ取り込み、正規化棋譜から候補局面を抽出し、固定深度参照探索と終盤oracleで初期解析を行った。結果は開発用の参考資料であり、正式独立評価、勝敗の因果断定、提出版の変更を意味しない。

今回の作業では、SGF正規化・データ置場・局面解析の既存未追跡モジュールに加え、ZIP取込とCLI実行を扱う `tools/game_analysis.py`、候補探索の比較と回帰検証を扱う `tools/game_analysis_compare.py`、契約テスト `tests/test_game_analysis.py` を追加した。品質ゲートのstrict対象へ5つのgame_analysisモジュールを登録した。

## 2. 実装上の修正

- manifestの `moves` はパスを除く着手数であるため、`tools/game_analysis_sgf.py` の照合を「全着手数−パス数」に修正した。最初の照合では76局中51局が `manifest_move_count_mismatch` となっていた。
- `tools/game_analysis_analysis.py` の解析receipt keyへ `game_key` と `ply` を加え、同一局面が別対局に現れた場合の対局メタデータ混同を防いだ。
- 再開時のidentityへ解析対象の `schedule_sha256` を加え、同じ件数でも別の局面列へ誤って再開しないようにした。

## 3. 取込結果

原本ZIPは `research_data/arena/raw/ranger-sgf-version-6-2026-12-18T19-21-14-997Z.zip`、SHA-256は `6c5ec31f84e491ff67848915de99f8deb42abfdbe216c7f388ed77837f8db18f` である。取込結果は次のとおり。

- manifestのversion_id: `6`、server_generation: `version-6`
- 正規化した対局: 76局（新規76、再利用0、隔離0、競合0、重複0）
- manifestの `complete` はfalse、`expected_game_count` は78、`downloaded` は76
- manifest記録の未完了スキップ1件とエラー1件（game_id 542の日付不一致）は診断索引へ保存
- 解析対象: 56局、除外: 20局（level0/level1の基準AI対局）
- 走査着手数: 3,424、抽出した候補局面数: 1,311

共有データ置場は `research_data/arena/` で、正規化棋譜、5種類の索引、原本ZIPを保持する。

## 4. 解析条件と結果

候補局面1,311件を固定深度4、終盤完全読み上限6空きマス・ノード上限1,500,000・時間上限10秒で解析した。条件IDは `ga-ref-d4-exact6` で、条件とsource hashは `analysis.json` の `condition` に保存した。終了コード0、完了1,311件、エラー0件だった。

| 項目 | 結果 |
|---|---:|
| 参照探索がcomplete | 1,246件 |
| 参照探索がnot_applicable_pass | 65件 |
| 参照最善集合への一致 | 797 / 1,246（63.96%） |
| Regretがある局面 | 1,246件（中央値0.0、平均3.395） |
| 終盤oracle検証済み | 381件 |
| 完全読みWDL損失 | 0件 |

敗因仮説の分類は、A（探索深度不足）がcontradicted 797・untested 514、B（評価関数）がcontradicted 381・untested 930、C（Move Ordering・探索効率）がuntested 1,311、D（終盤判断）がcontradicted 381・untested 930、E（時間・プロトコル）がuntested 1,311、F（複合・判定不能）がundetermined 1,311だった。候補探索との比較を実行していないため、C・Eは未検証であり、支持された敗因カテゴリはない。

## 5. 回帰ベンチマーク

解析結果から開発用回帰ベンチマークを生成した。D4対称キーで重複を除き、同一対局から最大1局面として56件を採用した。正式独立評価ではなく、候補比較の実行も未実施である。ラベルはendgame_exact 9件、evaluation_or_depth_weakness_candidate 47件、known_blunder_candidate 1件、reference_mismatch 48件だった。

## 6. 保存した証拠

作業worktreeの `evaluation_results/game-analysis-1/20261219-01/` に次を保存した。

- `extracted_positions.json`: 候補局面1,311件
- `analysis.json` / `analysis.md`: 解析結果と集計
- `receipts/`: 局面別receipt
- `state.json`: 実行完了状態
- `regression_benchmark.json` / `regression_benchmark.md`: 開発用回帰ベンチマーク
- `analyze-stdout.log` / `analyze-stderr.log` / `analyze-exit.txt`: 実行記録

## 7. 未実施と限界

- 候補AIとの時間予算付き比較（`game_analysis_compare.py compare`）と回帰ベンチマーク検証（`verify`）は未実行である。
- 参照探索は深度4の条件付き推定値であり、真の最善手や実際の敗着を意味しない。Regretの最大値には終局ボーナスを含む尺度が混在するため、値の大小だけで敗着を判定しない。
- 今回は開発用データの初期解析であり、正式独立評価や提出版への採用判断は行っていない。
