# Candidate-C Preparation 作業記録（引き継ぎ・完了記録）

更新日: 2026-12-17。作業ブランチ: `research/candidate-c-preparation`、worktree: `evaluation_results/worktrees/candidate-c-preparation`。

## 現在の状態

- 最新 `main`（`3e4a6c6`）へ fast-forward 済み。分岐なし。mainへの統合・pushは行っていない。
- 正式候補・独立開局・seedは未確定。正式独立評価用の未使用データは閲覧・選択していない。
- draft設定 `benchmark_sets/submission_candidate_c/template.json` は `plan` / `register` / `run` / `launch` のすべてで拒否される。
- 正式手順は [Candidate-C 正式事前登録・実験開始手順書](candidate_c_formal_evaluation_procedure.md) にまとめた。

## 機能分類

| 分類 | 機能 |
|---|---|
| 完成済み | 候補差し替え可能な設定形状検証、固定評価条件の強制、凍結ZIP/manifestのhash検証、候補Aのsource hash検証、wrapper生成、事前登録の排他保存、母集合とseedからの選択再構成、監査重複検証、seed再利用検査、Research Full品質証拠検証、`development_pairs`によるpair取得、pause要求と再開時の登録照合、手動停止のpair境界反映、二重起動防止と停止済み記録の履歴化、独立Windowsプロセス起動（detached `launch`）、AC必須ポリシー、canary（起動・CPU絶対値・基準比）、環境原因の限定再試行とAC違反の非再試行、適格/診断pair分離、50pair bootstrap集計、analysis.md出力、再集計検証、inventory・archive・各検証コマンド |
| 合成fixture・開発データで検証済み | 上記の設定・登録・起動・停止・再開・canary・AC・集計・証拠保全・draft拒否・独立プロセス起動記録 |
| 未実行（正式資産未確定のため） | 正式なheld-out母集合・監査・selection manifestの生成/登録、正式候補の確定、正式事前登録、本番起動、凍結Bとの実対局、実AC/バッテリー/スタンバイ環境での長時間検証 |

## 今回の修正

- 凍結ZIP `manual_evaluation.py` のmember hash誤記をテンプレートの `frozen.members` と `source_sha256` の両方で実bytesへ修正した。
- `configs/research_assets.json` の `candidate-b-smoke-population` hashの誤記を元の登録値へ戻し、`research-candidate-c` group・test要件・suiteを登録した。
- 品質証拠検証を共通 `tools.quality.verify_quality_report`（`scope=research-full`、`research_group=research-candidate-c`）へ統一した。
- 凍結ZIP・母集合・監査を許可済み研究資産rootから個別に解決し、母集合とseedから選択manifestを再構成して監査と照合するようにした。
- seed再利用検査がOrdering-3設定の `seeds` 辞書も対象にするよう修正した。
- AC必須化（`PowerPolicy(require_ac=True)`）とAC違反未完了attemptの非再試行を追加した。
- canaryをpairごとに実施し、起動上限・CPU絶対上限・基準比の劣化を検出するようにした。
- `analyze` に診断ラベルと実エラー件数の区別、`analysis.md`、`verify-analysis`、`verify-inventory`、`archive`、`verify-archive` を追加した。
- `launch` コマンドを追加し、独立Windowsプロセス（detached）として実行し、PID・creation time・ログを保存するようにした。終了時に `launch.json` を `launch-history/` へ移し、resume可能な状態にする。
- `_incomplete_cause` の探索path誤り、時間予算の安全余裕メッセージ、負の石差閾値の型検証を修正した。
- テストfixtureの選択manifestを50件の一意IDと正しいhashに修正し、起動・resume・draft拒否の回帰テストを追加した。

## 検証結果

| 日時 | 内容 | 結果 |
|---|---|---|
| 2026-12-17 | `tests/test_submission_candidate_c.py` と `research_tests/test_candidate_c_preparation.py` | 40 passed |
| 2026-12-17 | 対象3ファイルのRuff lint | PASS |
| 2026-12-17 | 対象3ファイルのRuff format check | PASS |
| 2026-12-17 | strict mypy（pyproject対象69ファイル） | PASS |
| 2026-12-17 | Quality Full（`py -3 -B tools/quality.py`） | 終了コード0、11工程すべてPASS |

## Quality Full 結果

- 対象commit: `3f1090d`（作業ツリーclean）。ソース変更なしの検証。
- 環境: Windows 直接CPython 3.13.5、`py -3 -B tools/quality.py`。
- 終了コード0。環境・モデル・strict scope・依存・lint・format・typing・pytest・smoke・snapshot・evidenceの全11工程がPASS。
- pytestは2,568件成功（失敗・エラー・スキップ0件、1,139.59秒）。独立smokeは1件成功（14.1秒）。strict mypyは69ファイル成功。
- 原証拠: `evaluation_results/quality-3708e50590974959bdaf1a415ad390ff/quality.json`（`passed=true`、`scope=full`、`model_errors=[]`、138ソースの開始・終了hash一致）。
- このQuality Fullは通常Fullの結果である。正式登録に必要なResearch Full証拠は、正式候補・独立序盤・seedを確定した後に `py -3 -B tools/quality.py --research-group research-candidate-c` で別途取得する。今回の準備では同suiteの2テストを直接実行して成功した範囲を記録し、Research Full証拠の取得成功とは扱わない。
