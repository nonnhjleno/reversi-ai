# Eval-2 引き継ぎ

更新日時: 2026-12-23 15:22 JST（基準コミット `114b598`、ブランチ `research/eval-2`、作業場所 `evaluation_results/worktrees/eval-2`）

## 1. 遵守状況と固定資産保護

- `AGENTS.md` SHA-256: `e8c0e74ef8e51dec9527a47d725057ddbf3820e22f542aeb26fa9f1270263703`（Ponytail lite 方針を維持）。
- Eval-1B由来のCRLF/LF差13ファイルは変更・コミットせず保全している。
- 既存教師台帳 `../eval-1b/research_data/eval-1b/dataset.sqlite3`（SHA-256 `1d56ea5a8641318962d91e5a281abc834a55a8ed1fac12926c43fa7b3b57fb6a`）、Eval-1B原証拠、凍結Candidate-C、正式独立評価資産は一切変更していない。

## 2. 完了済み監査・実装・検証

### 保護対局の除外監査（`evaluation_results/eval-2-initial/protect-audit.json`）

- `tools.eval_2_protect.collect_protected_games` と `audit_exclusion` を実台帳に適用した。
- 保護対局は **145対局**。
  - `train`: 全439,712局面、level 5ラベル付き101,069局面、保護除外18局面、利用可能101,066局面（25,607対局）、漏洩 **0**。
  - `validation`: 全54,780局面、level 5ラベル付き2,227局面、保護除外2,417局面（総保護2,442局面）、利用可能2,211局面（1,572対局）、漏洩 **0**。

### 教師値・候補手・offsetの独立監査（`evaluation_results/eval-2-initial/teacher-action-audit.json`）

- validation 512局面（通常着手4,418、相手パス41、終局1）について `encode_actions` と `harness/referee.py`、`Eval2Model.predict_row(row) + offset`、学習用 `tools.eval_2_optimize.predict`、`Eval2Model.own_value` を照合し、最大誤差 `3.55e-15` で一致を確認した。
- `Eval2Model.predict_row` 単体は終局 `offset` を加算しないため、推論時に `ActionFeatures` を評価する場合は `predict_row(action.row) + action.offset` が必須であることを `tests/test_eval_2_actions.py` の回帰テストで固定した。
- 空き6以下の59局面を `tools.search_quality.exact_endgame` と照合したところ、5件（5着手）で1石の差を検出した。これは Egaroucid が空きマスを残した終局で勝者に空き石数を加算する公式オセロ規則を採用しているのに対し、`exact_endgame` および `BitPosition.disc_difference` は盤上の石数差（空きマス未加算）を返す仕様差によるものである（勝敗符号は一致）。

### 小規模学習調査・評価器速度プロファイル・Python 3.14 互換

- 既存 Smoke（512局面）でRMSE 16.352石に留まった原因は、(1) 学習データ不足（4,096局面でも3段階 `initial4` の未学習列率 `unseen_rate = 0.8562`）、(2) 学習率・最適化（`rate=0.4` は発散、`rate=0.06, momentum=0.0` は収束途上）、(3) 過大な正則化（`alpha=0.1`）であることを確認した。`train=4096, rate=0.1, momentum=0.85, alpha=0.001` で RMSE `11.45`、regret `4.30`、top1 `0.388` まで改善することを確認した。
- 評価速度実測（200局面平均）: `W0 unrolled` **10.47 µs/eval**、`Eval2Model step`（4パターン・3段階）**20.84 µs/eval**、`Eval2Model linear` **35.22 µs/eval**、`patterns.indexes` **14.98 µs/eval**。`linear` モードは2段階の補間で同じ盤面の3進index計算を2回繰り返しているため、1回のindex生成で2段階を参照する最適化余地がある。
- Python 3.14.11（`../eval-1/research_data/eval-1/py314/python.exe`）で `eval_2_patterns`・`eval_2_features`・`eval_2_model` のインポートおよび推論スモークが正常終了した。

### 自律ランナーと品質確認

- 事前登録を `docs/reports/eval_2_preregistration.md`（Stage ID: `eval-2-stage-a-learning-20261223-01`）に固定した。
- `tools/eval_2_runner.py` と `tests/test_eval_2_runner.py` を追加し、`pyproject.toml` の strict mypy 対象へ登録した。
- 関連確認: `eval_2` 関連テスト **110 passed**、Ruff check/format 合格、strict mypy（10モジュール）合格。

## 3. 稼働中の Stage A 大規模学習と操作コマンド

- **作業ディレクトリ**: `research_data/eval-2-stage-a/`
- **稼働プロセス**: PID `17572`（作成時刻 `134425128031829054`、AGYバックグラウンドデーモンとして起動）
- **確認時点の進捗**: `4 / 24` タスク完了（`4096` の `init4_step_reg`, `init4_lin_reg`, `init4_lin_joint`, `edge_lin_reg` が `checkpoints/` に保存済み）、`edge_lin_joint` 実行中、推定残り約302秒。
- **保存済み原証拠**: `config-manifest.json`, `source-manifest.json`, `protected-games.json`, `state.json`, `events.jsonl`, `checkpoints/stage-*.json`, `checkpoints/stage-*.model.json`。

### 再開・状態確認・解析コマンド

直接CPython (`C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe`) で以下を実行する。

- **状態確認**:
  `python.exe -B -m tools.eval_2_runner status research_data/eval-2-stage-a`
- **一時停止要求**:
  `python.exe -B -m tools.eval_2_runner pause research_data/eval-2-stage-a`
- **再開**（AGYセッション終了等でプロセスが止まった場合、完了済みcheckpointのSHA-256を照合・再利用して未完了分から安全に再開）:
  `python.exe -B -m tools.eval_2_runner resume research_data/eval-2-stage-a`
  （※ 親ターミナルのジョブ終了で子プロセスが止められる環境では `worker research_data/eval-2-stage-a` を直接バックグラウンド起動する）
- **集計・分析**（`stage == 'review'` 到達後）:
  `python.exe -B -m tools.eval_2_runner analyze research_data/eval-2-stage-a`

## 4. 残工程（次セッション）

1. Stage A（24タスク）の完了確認と `analyze` による学習曲線・未学習率・regret/top1 比較。
2. 評価器高速化（`linear` 補間の1回index化・パターン数削減等）の実装と速度比較。
3. 探索検証（Stage B: 固定深度200局面以上、6.5秒・9秒各144局面以上、Game Analysis回帰、独立終盤oracle）および開発用対局（Stage C: 6.5秒・9秒各20ペア40局、TT無効、`adap-d3-ekh-m1`、1ワーカー）の事前登録と実行。
4. 最終ソースでの Quality Full・Research Full・Python 3.14 適合性確認・原証拠アーカイブ照合。
5. `docs/reports/eval_2_final.md`・`docs/reports/eval_2_guide.md`・`docs/開発計画.md`・`docs/研究ロードマップ.md` の更新とコミット（`main` 統合・push・正式採用・Candidate-E評価は行わない）。
