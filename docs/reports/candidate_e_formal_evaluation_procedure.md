# Candidate-E 正式評価 運用・集計手順書

この文書は、Candidate-Eの事前登録済み設定を使い、品質証拠の確認から正式登録、独立プロセスでの本番起動、監視、停止・再開、集計まで進める手順をまとめる。対象設定は [`20261229-01.json`](../../benchmark_sets/submission_candidate_e/20261229-01.json) である。Candidate-E準備候補はEval-1B L4評価器とSpeed-3 s5の3オプションを適用した `eval1b-l4-adap-d3-ekh-m1` で、凍結Candidate-Cを比較対象Bとする。

## 1. 固定条件と制約

正式評価の条件は既存資料と設定ファイルに従う。

- 50ペア・100局、各ペアは同一開局で先後交換する2局、1ワーカー直列実行。
- 候補AはEval-1B L4評価器と `adap-d3-ekh-m1` にSpeed-3 s5を適用し、TTを無効にした構成である。L4重みは登録外部資産 `research_data/eval-1b/fit-100000.json`（SHA-256 `584b82be00d83353ec1bf049f7e68bc79f436dee07ac8d78c32bf7c0b3d78dff`、366,992 bytes）を起動時にSHA-256照合して読み込む。`candidate_e.py` がL4評価器、`share_leaf_mask`・`skip_leaf_coordinates`・`known_coordinate`、`adap-d3-ekh-m1`、Bitboard、TT容量0、時間policyを探索呼び出しへ渡す。内部探索上限は6.5秒、停止余裕0.5秒、新深度余裕1.0秒、応答目標7秒、起動期限5秒、通常コマンド期限1秒、genmove外部期限10秒。
- 比較対象Bは凍結Candidate-CのZIP（SHA-256 `0e0ac3ce5604684b50ca7b0dbfc5b82575e36c1a80a72c844f95593349c48d91`、7 member）である。Bは環境変数を除去した通常起動の既定プロファイル（6.5秒、s5なし）を変更せず、Candidate-Dから継承したB用アダプター（SHA-256 `6e62a5c1936817744271b0efd5917698d486452f7dab5e9f0ea8bc924808d694`）経由で評価用traceを接続する。Bの予算は既登録6.5秒探索を維持するための免除であり、予算検証済みと同一視しない。Aの予算はtraceで実測検証する。
- 統計はbootstrap 20,000回、信頼水準0.95。合格条件は勝点率55%以上、95%区間下限0.5超、平均石差正、平均石差の95%区間下限0超、全8軸verified、安全性違反0である。
- 正式評価用の独立50開局と登録済みseed（generation `202612290702`、selection `202612290712`、match `202612290722`、bootstrap `202612290732`）は、Smoke、調整、学習に使用しない。EのSmokeは開発専用資産 `candidate-b-smoke-population` と別seedを使う。母集団512件を生成し、除外後500件から50ペアを選択し、既存case・D4軌道との重複が0件であることを監査で確認した。母集団SHA-256は `48c9146c1e8bd70de49e51b15742282496861ea82dfefb7b8ee1d0cb96e57900`、population hashは `d574ce39d7aa3136023bccd2f7d8414cd0b560905b541c67aefa66c799c27912`、監査SHA-256は `af1a2d1718d79f0af4a56552b72d8e68784d100f51c5b5214a275fbf1b892495` である。
- 9秒版は別研究条件として維持し、今回の6.5秒正式比較へ混在させない。9秒条件は内部上限なし・応答目標9.5秒（停止余裕0.5秒、新深度余裕1.0秒）で、開発対局とStage C既存証拠との照合および正式採用時の別ZIPとして扱う。
- 品質証拠は `research-candidate-e` のResearch Full（`scope=research-full`）で取得し、現在のsource bytesと一致するものだけを使う。timeout延長、CPU閾値緩和、品質ゲート弱体化は行わない。
- 設定の候補A環境へ `REVERSI_TT_CAPACITY=0` を追加しない。TTは既定無効であり、環境変数で上書きしない。

## 2. 事前確認

リポジトリルートのcleanなworktreeで作業する。`target_commit` はHEADの祖先である必要がある。

1. 設定・登録対象source・凍結ZIP・独立序盤・seed・L4外部資産・品質証拠の現行性を確認する。
2. AC電源、バッテリー残量、省電力状態、他の重いプロセスを確認する。品質検証やpytestと並行してcanary計測を行わない。
3. 独立Smokeの結果（`smoke-result.json` の `passed=true`、両局の `game_status=complete`、`protocol_status=verified`、Aの `budget_status=verified`、Bの免除とtrace artifact、環境ブロッカーなし）を確認する。Smokeは開発専用開局 `candidate-b-smoke-population` と開発seedで実行し、正式開局・正式seedは使用しない。失敗したSmoke証拠は削除・上書きしない。
4. 凍結Candidate-Cの通常動作がアダプターで変更されていないことを、関連テストとSmokeのcanary参照で確認する。Bの予算免除とAの実測予算検証を区別する。
5. Python 3.13.5と3.14.11の実プロトコル検証、Game Analysis 56局面回帰、L4重みを含む登録外部資産のハッシュを確認する。検証補助の結果は `evaluation_results/submission-e/validation/` に保存する。

## 3. Research Full 品質証拠

リポジトリルートで次を実行する。

```powershell
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
& $python -B tools/quality.py --research-group research-candidate-e
```

成功時に表示された `evaluation_results/quality-*/quality.json` の親ディレクトリを設定の `quality.report` へ記録する。`tools.quality.verify_quality_report` は、Research Full scope、必須工程の成功、`model_errors=[]`、現在のsource fingerprint、manifest資産hash、suite test evidence、publicationを照合する。source bytesが変わった場合は証拠を再生成せずにhashだけを書き換えず、新しいResearch Fullを取得する。品質証拠の参照を更新したら日本語メッセージでコミットし、clean worktreeを保つ。

## 4. 事前登録と起動

すべてリポジトリルートで、設定ファイルを `--config` に指定して実行する。

```powershell
$config = 'benchmark_sets/submission_candidate_e/20261229-01.json'
& $python -B -X utf8 -m tools.submission_candidate_e --config $config plan
& $python -B -X utf8 -m tools.submission_candidate_e --config $config register
& $python -B -X utf8 -m tools.submission_candidate_e --config $config launch
```

- `plan` は設定・候補A source・L4外部資産・凍結ZIP・品質証拠・seed再利用・序盤選択・予算設定をファイル変更なしで確認し、`ready=true` を返す。
- `register` は同じ検証後に `registration.json` と `launchers/A.py`・`launchers/B.py` を保存し、既存登録と内容が異なる場合は失敗する。B launcherのSHA-256は設定Bの予算免除対象と一致する必要がある。
- `launch` は登録を再照合し、`run` を独立Windowsプロセス（detached）として起動してPID・creation time・ログpathを `launch.json` へ保存する。詳細ログは `logs/` に保存される。
- 二重起動は `launch.lock`・`run.lock`・生存PIDのcreation time照合で拒否される。終了済みPIDの記録は `launch-history/` へ移す。
- このPCのIntel Core Ultra 5 125Hは高性能側と効率側で同一処理の時間が約3倍異なり、全CPUを許可したまま起動すると効率側へ配置されたcanaryがCPU上限を超えて安全停止する。閾値は変更せず、既存の検証で使われた高性能側8論理CPU（affinity mask `0xFC03`、64515）へランナーと子孫を固定する。`evaluation_results/submission-e/validation/resume_pinned.py` は自プロセスへこのmaskを設定してからCLIを起動し、子孫へ継承させる。初回起動も同じmaskで実行する。

```powershell
& $python -B -X utf8 evaluation_results/submission-e/validation/resume_pinned.py --config $config launch
```

## 5. 監視・停止・再開

```powershell
$config = 'benchmark_sets/submission_candidate_e/20261229-01.json'
& $python -B -X utf8 -m tools.submission_candidate_e --config $config status
& $python -B -X utf8 -m tools.submission_candidate_e --config $config pause
& $python -B -X utf8 evaluation_results/submission-e/validation/resume_pinned.py --config $config --resume launch
```

- `status` は登録内容、完了・判断済みpair数、次pair、pause要求、生存PID、pair別判断を返す。
- `pause` は現在のpairを分割せず、pair境界で停止する要求を保存する。
- `--resume launch`（または `resume`）は登録・source・品質・凍結対象・L4資産・序盤選択を再照合し、完了済みpairの原証拠を再検証して再利用する。完了pairは再実行しない。再開CLIは必ず上記の固定affinity wrapperから起動し、起動後に `GetProcessAffinityMask` でランナーと子プロセスのmaskが64515であることを確認する。
- 環境停止（AC未接続、電源不明、低残量、性能劣化など）では安全に停止し、未完了attemptと停止理由を保存する。AC違反の未完了attemptは自動再試行しない。
- canaryは参照試料を3件集め、pairごとに起動時間・CPU絶対値・基準比を検査する。CPU上限0.05秒、参照試料中央値の2倍、起動上限3秒は変更しない。基準値と結果は `canary-reference.json` と `canary.jsonl` に保存する。固定affinityでも一時的な基準比超過が出る場合は、事前登録済みの再試行後に判定される。停止した場合は `stop-*.json`・`canary.jsonl`・`launch-history/` を保全し、同じ設定のままwrapperから再開する。

## 6. 原証拠の確認

本番出力先は `evaluation_results/submission-e/20261229-01/` である。

- `registration.json`、`launch.json`、`run-state.json`、`launch-end.json`（終了時）、`logs/`、`canary*.json*` を確認する。
- 各pairは `pairs/<pair-key>/pair_resolution.json` で判断を確認する。適格完了は `status=eligible_final` である。
- 選択したattempt配下に `complete.json`、`report.json`、`environment.json`、`input.json`、`opening.json`、`elapsed.json`、`memory.json`、`schedule.json` が保存される。両局の通信・合法性・予算検証と、Aの予算trace・Bの免除trace artifact、L4外部資産hashを確認する。
- 最初の適格ペアが完了しても100局全体の完了とは区別する。全100局の終了前に正式採用・凍結・提出を行わない。

## 7. 集計・再集計・証拠保全

```powershell
& $python -B -X utf8 -m tools.submission_candidate_e --config $config analyze
& $python -B -X utf8 -m tools.submission_candidate_e --config $config verify-analysis
& $python -B -X utf8 -m tools.submission_candidate_e --config $config inventory
& $python -B -X utf8 -m tools.submission_candidate_e --config $config verify-inventory
& $python -B -X utf8 -m tools.submission_candidate_e --config $config archive
& $python -B -X utf8 -m tools.submission_candidate_e --config $config verify-archive
```

- `analyze` は全pairの原証拠を再検証し、全8軸、統計、環境障害、診断ラベルと実エラー件数を `analysis.json` と `analysis.md` へ保存する。
- `verify-analysis` は保存済み集計を原証拠から再計算して一致を確認する。
- `inventory` は出力ファイルのbytesとSHA-256を保存し、`verify-inventory` は破損・欠落・余分なファイルを検出する。
- `archive` は決定的なtar.gzとsidecar記録を作成し、`verify-archive` はアーカイブhashと全メンバーを照合する。

## 8. 採否と凍結

- 全基準を満たした場合のみCandidate-Eとして凍結し、別ブランチで6.5秒版と9.0秒版の提出ZIPを生成・展開検証する。ZIPには登録済みL4重みJSONを同一bytesで含め、候補Aのsource・外部資産・時間設定を実行時に照合する。
- 基準未達の場合は `not_qualified` と記録し、正式採用・凍結・ZIP生成を行わない。原証拠と残課題は保全する。
- 正式評価の結果と起動記録は起動記録・評価結果文書に記録する。大学提出サーバーへのアップロードは行わない。
