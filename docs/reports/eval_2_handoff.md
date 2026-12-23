# Eval-2 引き継ぎ

状態: 着手時監査と研究用index抽出器の正確性テストを実施。Eval-2全体は未完了。学習・探索・自律ランナーはまだない。教師合法手監査のみ `eval-2-teacher-legal-audit-01` を事前記録し実施した。稼働中のEval-2 PID・進捗・ETA・モデルはない。status/pause/resume/analyzeコマンドは未実装であり、既存Eval-1BのコマンドをEval-2の操作手順として扱わない。

作業先は `evaluation_results/worktrees/eval-2`、ブランチ `research/eval-2`、起点は `8e031a75e994f9f4a08d57a86d3253379521eeae`。main統合・pushはしていない。`docs/reports/eval_2_audit.md` に現時点の固定資産比較・台帳集計・既存実装・調査資料と未確認事項を記録した。

追跡対象559ファイルを元のEval-1B worktreeと実bytes比較し、13件の改行差を専用worktree側だけで元に揃えた。13件はGitの変更表示が残るが、元の実bytesの保護のために意図している。依頼外変更として追加・コミットしない。初期抽出器・監査資料は `37278e0` としてコミット済み。以後の学習部品・試験・資料は未コミット。次のコミット前に差分、品質条件、固定資産の実bytesを確認する。

初期の関連テスト118件の証拠は `evaluation_results/eval-2-initial/pytest.log` と `pytest-exit.txt`。最終ソースのFull、Research Full、Python 3.14での全体互換、棋力、安全性は未検証。直接Python 3.14.11は `../eval-1/research_data/eval-1/py314/python.exe` にあり、抽出器の基本smokeだけは成功した。新しいパターン抽出器と既存N-tuple関連テスト141件、追加モジュールのRuff・strict mypyは成功した。研究用の未学習index抽出器は `reversi_player/eval_2_patterns.py`、契約は `eval_2_pattern_design.md`。凍結版と探索には組み込んでいない。教師合法手の全件照合は `eval_2_teacher_audit_protocol.md` と `evaluation_results/eval-2-initial/teacher-legal-audit*` に記録した。元の教師台帳と原証拠は変更していない。データ・証拠は元のEval-1B worktreeから読み取り専用で参照する。

次の作業: 元のEval-1B資料・契約・独立評価除外集合を照合し、既存test・開発用validation・Game Analysis・正式独立評価を学習と新しい独立testから適切に分離する。教師原出力・候補の符号と尺度、独立oracleによる合法性を検証する。Stage A調査を完了し、座標・D4の重複加算・色交換・パス・石差尺度とモデル容量を設計する。各実験のデータhash、source fingerprint、予算、停止・再試行条件を開始前に登録する。既存N-tuple、学習基盤、Eval-1B独立ランナーを調査・再利用し、必要な比較・実装・テストを進める。

長時間処理の起動条件（実装・登録、初回バッチ、原証拠、再開手順、PID識別と引き継ぎ）は未達。計算が動いているという報告をしない。最終ソースでQuality Fullと必要なResearch Fullを実行し、要求された探索・条件付き対局とアーカイブ照合を終えるまで研究完了としない。

次のセッション用: この引き継ぎと `eval_2_audit.md` を読み、`git status`、`git worktree list`、実行プロセス、元と作業側の固定資産の実bytesを確認する。上記13件と既存原証拠を保護し、Eval-2の目的・禁止事項・事前登録・自律実行要件を維持して続行する。main統合・pushは行わない。

## 途中段階の品質Full完了

2026-12-23 16:22:25 JST、現時点のソースに対するFullを独立起動した。所有runner PID `23976`、作成時刻UTC `2026-12-23T07:22:25.9254873Z`。実終了値0、pytest 2,791件、smokeと11必須工程の成功を確認した。既存verify_quality_reportで原証拠と当時の現行source hashを照合した。品質JSONのSHA-256は `39e22fa4879e7c1d9b6055b784357396ef23b73e0423f230aa804a70861edfa4`。今回のFullは作業途中の品質確認であり、今後ソースが変われば最終ソースのFullを再実行する。

runner識別情報は `evaluation_results/eval-2-initial/quality-launch.json`、Fullの出力は `evaluation_results/eval-2-initial/quality-full.log`、実終了値は `evaluation_results/eval-2-initial/quality-full-step.json`、Fullの原証拠は `evaluation_results/quality-1c2ef0678a9a4e88bc9bce2e2f50321b/`。正常判定には実終了値、quality.jsonの全必須工程、証拠検証とsource hashを照合する。プロセス不在やログ末尾だけを成功としない。

この実行は完了済みで再起動しない。後続変更でソースが変われば最終ソースに対するFullを別途実施する。

## ランナー調査

`docs/reports/eval_2_runner_design.md` に既存のプロセス・ロック・状態保存の再利用候補と、Eval-1B固有の停止条件、既存fitのhash照合、アクセス拒否時の扱いなどの未対応事項を記録した。設計文書であり、Eval-2の自律ランナーや実験の事前登録が完成したものではない。

## 学習・蒸留の設計メモ

`docs/reports/eval_2_learning_design.md` に、疎なパターン特徴、親局面の候補手値、パス・終局、同値手と分割境界の検証事項を記録した。実験条件としての登録・実装・学習・結果ではない。変更後は対象ソースで必要な品質検証を取り直す。

## 旧証拠アーカイブの再照合準備

Eval-1BのZIPとinventoryの全7,317メンバー照合を `eval_2_inventory_audit_protocol.md` に固定し、証拠用の読み取り専用スクリプトを準備した。品質Full後に既存 `tools.quality.run_step` で一度だけ実行し、7,317件の名前・サイズ・hashが一致、不一致0、実終了値0を確認した。結果JSON・step JSON・原ログは `evaluation_results/eval-2-initial/eval1b-inventory-verify*` に保存した。

## 学習用部品と少数実台帳監査

`reversi_player/eval_2_features.py` は重複を正規化した段階別疎特徴、`tools/eval_2_optimize.py` は疎な全バッチRidge勾配とvalidation早期停止、`tools/eval_2_data.py` は旧testを読まず保護対局・D4キー・教師欠落・DB hashとSQLite sidecarを検査する開発データ読取部品。いずれも研究用であり、実データの学習・探索・正式採用は未実施。追加sourceと関連testは未コミット。直近関連テスト58件、strict mypy、Ruffはすべて終了値0で、証拠は `evaluation_results/eval-2-initial/eval2-related-checks-v2.json` と各log。以前のFullはこの後のsource変更を含まず、最終Fullを再実行する。

`eval_2_reader_audit_protocol.md` の01・02として、旧台帳からtrain 128・validation 32を読み取る監査を実施。WAL検出追加後の02は実終了値0で、01と選択hashが一致。02結果JSONのSHA-256は `92965664921c0ef6eb8edeca69edbc9d962247b621b6122597ac861b04c69d91`。選択範囲で保護対局に該当した行は0件。保護対局を除外する動作は人工SQLiteで検査したが、実データの全保護対象の完全性を証明するものではない。原証拠は `evaluation_results/eval-2-initial/development-reader-audit*`。

次は、全保護対象と新独立testの確保・漏洩監査、順位・混合損失、モデル形式・破損検証、計算予算と比較条件の事前登録、既存部品を使う自律runnerの実装と初回バッチを進める。現在、Eval-2学習runner・PID・チェックポイント・pause/resume/analyzeコマンドは存在しない。大規模な学習・評価を起動したとは扱わない。
