# Candidate-C Preparation 作業記録（引き継ぎ用）

更新日: 2026-12-17。作業ブランチ: `research/candidate-c-preparation`、worktree: `evaluation_results/worktrees/candidate-c-preparation`。

## 現在の状態

- 最新 `main`（`3e4a6c6`）へ fast-forward 済み。分岐なし。
- 中断前の未追跡実装 `tools/submission_candidate_c.py`（2,018行）を保全した。初回保全時のSHA-256は `78ea2f7761f6b793e11f84f01591ad4102b4d259b497e7897d7862a7a28cea59`。
- バックアップ: `evaluation_results/candidate_c_preparation_backup_submission_candidate_c.py`（Git管理外）。
- 正式候補・独立開局・seedは未確定。正式独立評価用の未使用データは閲覧・選択していない。

## 引き継ぎ時点の機能分類

| 分類 | 機能 |
|---|---|
| 完成済み | 候補差し替え可能な設定形状検証、固定評価条件の強制、凍結ZIP/manifestのhash検証、wrapper生成、事前登録の排他保存、`development_pairs`によるpair取得、pause要求、再開時の登録照合、`analyze`の基本集計、`inventory` |
| 実装済み・未検証 | wrapper起動canary、CPU絶対値と相対基準、環境原因の限定再試行、適格/診断pair分離 |
| 設計上の問題あり | 品質証拠がCI Recoveryの共通検証（Research Full scope・publication・資産・source）を使わず独自実装。`PowerPolicy`に`require_ac=True`がない。凍結B・母集合・監査を許可済み研究資産rootから解決しない。seed再利用検査が`configs/ordering_3`の`seeds`項目を検出しない。選択を登録manifestから読むだけで母集合とselection_seedから再構成しない |
| 実装途中 | `analyze`が`analysis.md`・診断pair・faultラベルと実エラーの区別・再集計比較を出力しない。アーカイブ作成・検証コマンドがない。pairごとのcanaryがない |
| 未実装 | Candidate-C用research-group/suite、`configs/research_assets.json`登録、設定テンプレート・事前登録テンプレート、単体・回帰テスト、設計・運用手順文書、検証結果記録 |

## 作業予定

1. 共通品質基盤・AC必須・研究資産解決・選択再構成・seed再利用検査を統合する。
2. Candidate-C用research-groupとsuiteを追加する。
3. 設定テンプレート・事前登録テンプレート・運用手順・PowerShellコマンドを整備する。
4. 単体・回帰テスト、合成fixtureによる登録・起動・停止・再開、fail-closed検証を実施する。
5. Ruff、strict mypy、Quality Fullを実行し、結果と残課題を記録する。

## 検証履歴

| 日時 | 内容 | 結果 |
|---|---|---|
| 2026-12-17 | ブランチ状態・祖先関係確認 | `fa06c69` は `main` の祖先。`main` が11コミット先行。未コミットは未追跡 `tools/submission_candidate_c.py` のみ |
| 2026-12-17 | 最新mainへの同期 | `git merge --ff-only main` 成功（`fa06c69..3e4a6c6`）。未追跡ファイルのhashは不変 |
