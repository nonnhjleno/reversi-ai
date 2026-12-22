# Candidate-D 正式評価 運用・集計手順書

この文書は、Candidate-Dの事前登録済み設定を使い、品質証拠の確認から正式登録、独立プロセスでの本番起動、監視、停止・再開、集計まで進める手順をまとめる。対象設定は [`20261221-02.json`](../../benchmark_sets/submission_candidate_d/20261221-02.json) である。旧experiment `20261221-01` はAC電源切断により40/50ペアで安全停止し、原証拠を保全したまま新experiment `20261221-02` で改めて事前登録・本番起動した。`20261221-02` は2026-12-22に50ペア・100局を完了し、集計・検証・アーカイブまで実行した。結果は `not_qualified` で、正式採用・凍結・提出は未実施である。

## 1. 固定条件と制約

正式評価の条件は既存資料と設定ファイルに従う。

- 50ペア・100局、各ペアは同一開局で先後交換する2局、1ワーカー直列実行。
- 候補Aは `adap-d3-ekh-m1` にSpeed-3 s5を適用し、TTを無効にした構成（manual-mobility W0、Bitboard、Alpha-Beta、時間優先反復深化）。内部探索上限は6.5秒で、既存の5%停止余裕により約6.175秒で停止する。応答目標7秒、起動期限5秒、通常コマンド期限1秒、genmove外部期限10秒。
- 比較対象Bは凍結Candidate-CのZIP（SHA-256 `0e0ac3ce5604684b50ca7b0dbfc5b82575e36c1a80a72c844f95593349c48d91`）である。Bは環境変数を除去した通常起動の既定プロファイル（6.5秒、s5なし）を変更せず、評価用traceをD用アダプター経由で接続する。Bの予算は既登録6.5秒探索を維持するための免除であり、予算検証済みと同一視しない。Aの予算はtraceで実測検証する。
- 統計はbootstrap 20,000回、信頼水準0.95。合格条件は勝点率55%以上、95%区間下限0.5超、平均石差正、平均石差の95%区間下限0超、全8軸verified、安全性違反0である。
- 正式評価用の独立50開局と登録済みseed（selection `202612210712`、match `202612210722`、bootstrap `202612210732`）は、Smoke、調整、学習、旧experiment `20261221-01`には使用しない。DのSmokeは開発専用資産 `candidate-b-smoke-population` と別seedを使う。`20261221-01` の選択済み50件・適格母集団や既存case・D4軌道とも重複しないことを監査で確認した。
- 9秒版は別研究条件として維持し、今回の6.5秒正式比較へ混在させない。
- 品質証拠は `research-candidate-d` のResearch Full（`scope=research-full`）で取得し、現在のsource bytesと一致するものだけを使う。timeout延長、CPU閾値緩和、品質ゲート弱体化は行わない。
- 設定の候補A環境へ `REVERSI_TT_CAPACITY=0` を追加しない。TTは既定無効であり、環境変数で上書きしない。

## 2. 事前確認

リポジトリルートのcleanなworktreeで作業する。`target_commit` はHEADの祖先である必要がある。

1. 設定・登録対象source・凍結ZIP・独立序盤・seed・品質証拠の現行性を確認する。
2. AC電源、バッテリー残量、省電力状態、他の重いプロセスを確認する。品質検証やpytestと並行してcanary計測を行わない。
3. 独立Smokeの結果（`smoke-result.json` の `passed=true`、両局の `game_status=complete`、`protocol_status=verified`、Aの `budget_status=verified`、Bの免除とtrace artifact、環境ブロッカーなし）を確認する。`20261221-02` は候補A・凍結Candidate-Cの資産が旧experimentと同一であるため、開発専用開局で取得済みの `evaluation_results/submission-d/smoke-20261221-150655/` を参照する。新experimentの正式開局・正式seedはSmokeに使用しない。失敗した旧Smoke証拠は削除・上書きしない。
4. 凍結Candidate-Cの通常動作がアダプターで変更されていないことを、関連テストとSmokeのcanary参照で確認する。Bの予算免除とAの実測予算検証を区別する。

## 3. Research Full 品質証拠

リポジトリルートで次を実行する。

```powershell
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
& $python -B tools/quality.py --research-group research-candidate-d
```

成功時に表示された `evaluation_results/quality-*/quality.json` の親ディレクトリを設定の `quality.report` へ記録する。`tools.quality.verify_quality_report` は、Research Full scope、必須工程の成功、`model_errors=[]`、現在のsource fingerprint、manifest資産hash、suite test evidence、publicationを照合する。source bytesが変わった場合は証拠を再生成せずにhashだけを書き換えず、新しいResearch Fullを取得する。品質証拠の参照を更新したら日本語メッセージでコミットし、clean worktreeを保つ。

## 4. 事前登録と起動

すべてリポジトリルートで、設定ファイルを `--config` に指定して実行する。

```powershell
$config = 'benchmark_sets/submission_candidate_d/20261221-02.json'
& $python -B -X utf8 -m tools.submission_candidate_d --config $config plan
& $python -B -X utf8 -m tools.submission_candidate_d --config $config register
& $python -B -X utf8 -m tools.submission_candidate_d --config $config launch
```

- `plan` は設定・候補A source・凍結ZIP・品質証拠・seed再利用・序盤選択・予算設定をファイル変更なしで確認し、`ready=true` を返す。
- `register` は同じ検証後に `registration.json` と `launchers/A.py`・`launchers/B.py` を保存し、既存登録と内容が異なる場合は失敗する。B launcherのSHA-256は設定Bの予算免除対象と一致する必要がある。
- `launch` は登録を再照合し、`run` を独立Windowsプロセス（detached）として起動してPID・creation time・ログpathを `launch.json` へ保存する。詳細ログは `logs/` に保存される。
- 二重起動は `launch.lock`・`run.lock`・生存PIDのcreation time照合で拒否される。終了済みPIDの記録は `launch-history/` へ移す。

## 5. 監視・停止・再開

```powershell
$config = 'benchmark_sets/submission_candidate_d/20261221-02.json'
& $python -B -X utf8 -m tools.submission_candidate_d --config $config status
& $python -B -X utf8 -m tools.submission_candidate_d --config $config pause
& $python -B -X utf8 -m tools.submission_candidate_d --config $config --resume launch
```

- `status` は登録内容、完了・判断済みpair数、次pair、pause要求、生存PID、pair別判断を返す。
- `pause` は現在のpairを分割せず、pair境界で停止する要求を保存する。
- `--resume launch`（または `resume`）は登録・source・品質・凍結対象・序盤選択を再照合し、完了済みpairの原証拠を再検証して再利用する。完了pairは再実行しない。
- 環境停止（AC未接続、電源不明、低残量、性能劣化など）では安全に停止し、未完了attemptと停止理由を保存する。AC違反の未完了attemptは自動再試行しない。
- canaryは参照試料を3件集め、pairごとに起動時間・CPU絶対値・基準比を検査する。CPU上限0.05秒、参照試料中央値の2倍、起動上限3秒は変更しない。基準値と結果は `canary-reference.json` と `canary.jsonl` に保存する。

## 6. 原証拠の確認

本番出力先は `evaluation_results/submission-d/20261221-02/` である。旧experiment `20261221-01` の出力と未完了attemptは上書き・削除せず保全し、再開には使わない。

- `registration.json`、`launch.json`、`run-state.json`、`launch-end.json`（終了時）、`logs/`、`canary*.json*` を確認する。
- 各pairは `pairs/<pair-key>/pair_resolution.json` で判断を確認する。適格完了は `status=eligible_final` である。
- 選択したattempt配下に `complete.json`、`report.json`、`environment.json`、`input.json`、`opening.json`、`elapsed.json`、`memory.json`、`schedule.json` が保存される。両局の通信・合法性・予算検証と、Aの予算trace・Bの免除trace artifactを確認する。
- 最初の適格ペアが完了しても100局全体の完了とは区別する。全100局の終了前に正式採用・凍結・提出を行わない。

## 7. 集計・再集計・証拠保全

```powershell
& $python -B -X utf8 -m tools.submission_candidate_d --config $config analyze
& $python -B -X utf8 -m tools.submission_candidate_d --config $config verify-analysis
& $python -B -X utf8 -m tools.submission_candidate_d --config $config inventory
& $python -B -X utf8 -m tools.submission_candidate_d --config $config verify-inventory
& $python -B -X utf8 -m tools.submission_candidate_d --config $config archive
& $python -B -X utf8 -m tools.submission_candidate_d --config $config verify-archive
```

- `analyze` は全pairの原証拠を再検証し、全8軸、統計、環境障害、診断ラベルと実エラー件数を `analysis.json` と `analysis.md` へ保存する。
- `verify-analysis` は保存済み集計を原証拠から再計算して一致を確認する。
- `inventory` は出力ファイルのbytesとSHA-256を保存し、`verify-inventory` は破損・欠落・余分なファイルを検出する。
- `archive` は決定的なtar.gzとsidecar記録を作成し、`verify-archive` はアーカイブhashと全メンバーを照合する。

## 8. 未確認事項

- 旧experiment `20261221-01` は40/50ペア完了時にAC電源切断を検知して安全停止し、41ペア目に未完了のAC違反attemptを残すため再開・再試行しない。`20261221-02` は未使用の独立開局・新seedで50ペア・100局を完了し、全ペアが `eligible_final`、全8軸verified、安全性違反0だった。事前登録した採否基準は未達（`not_qualified`、勝点率0.535、95%区間[0.47, 0.605]、平均石差2.98、95%区間[-0.03, 6.02]）で、正式採用は未実施である。結果と証拠の詳細は[起動記録・評価結果](candidate_d_formal_evaluation_launch_20261221-02.md)に記録した。
- 100局完了と正式な統計判定は実行済みである。採用審査、正式採用、提出候補の凍結、提出は本手順の対象外であり、未実施である。
- 大学提出サーバー（Python 3.14、1コア、2GB、ネットワーク不可、ZIP 100MB）の実機での動作・時間・メモリ・互換性は未確認である。
- 実バッテリー・AC切替・スタンバイを伴う長時間環境検証は未実施である。
