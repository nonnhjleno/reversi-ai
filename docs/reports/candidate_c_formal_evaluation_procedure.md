# Candidate-C 正式事前登録・実験開始手順書

この文書は、Candidate-C 独立評価の準備済み実装を使い、正式事前登録から実験開始まで進める手順をまとめる。今回の準備作業では正式候補・独立序盤・seedを確定せず、`benchmark_sets/submission_candidate_c/template.json` のdraft状態と合成fixtureによる検証だけを行う。

## 1. 固定条件と制約

正式評価契約は既存資料に従う。

- 50ペア・100局、各ペアは同一開局で先後交換する2局。
- 候補Aの内部探索上限は6.5秒。応答目標7秒、起動期限5秒、通常コマンド期限1秒、genmove外部期限10秒。
- 1ワーカー直列実行。bootstrapは20,000回、信頼水準0.95。
- 合格条件は勝点率55%以上、95% CI下限が0.5超、平均石差が正、95% CI下限が0超、全8軸verified、安全性違反0。
- 固定比較対象Bは `phase10b-frozen-candidate` の凍結ZIPとmanifest hash。候補Aは設定で指定し、コードへ埋め込まない。第一候補は `adap-d3-ekh-m1`、有力な代替候補は `adap-int-ekh-m1` だが、どちらを正式登録するかは設定ファイルで決める。
- 正式評価用の未使用開局・seedを準備段階で閲覧・消費しない。テストは合成fixtureと開発専用データだけを使う。
- draft設定（`status: draft_not_authorized_for_games`）は `plan`、`register`、`run`、`launch` のすべてで拒否される。

## 2. 事前準備

1. 対象commitを決め、リポジトリルートの clean なworktreeで作業する。`target_commit` は実際のHEADの祖先である必要がある。
2. `benchmark_sets/submission_candidate_c/template.json` を複製し、実験IDに合わせた設定ファイルを作る。
3. `status` を `preregistered` に変更する。
4. `experiment` を `YYYYMMDD-NN` 形式の新しいIDへ変える。
5. `target_commit` を対象commitの40桁SHA-1へ変える。
6. 候補Aの `id`、`environment`（`REVERSI_MOVE_ORDERING` など）、`source_root`、`entrypoint`、`source_sha256` を実際のsource bytesへ合わせる。`source_root` はリポジトリ内の相対pathで、配下の全ファイルhashと厳密に一致させる。
7. 独立評価用のheld-out序盤母集合・監査・選択manifestを別途確定し、許可済み研究資産rootへ配置する。母集合・監査・selection manifestの各hash、`population_size`、`selection_seed`、`match_seed`、`bootstrap_seed` を設定へ記録する。未使用のseedを使う。既存設定とのseed重複は `_verify_seeds` が拒否する。
8. 選択manifestは母集合と `selection_seed` から `harness.openings.select_entries` で再生できる内容にする。監査には対象case・D4軌道との重複0件を記録する。
9. `configs/research_assets.json` の `research-candidate-c` に必要な公開資産を登録する。非公開populations・監査はリポジトリへ追加せず、許可された研究資産rootから解決する。
10. 実験条件・品質証拠の `quality.report` は、現在のsource bytesに対応するResearch Fullの出力ディレクトリを指す。

## 3. Candidate-C専用 Research Full の取得

通常FullはResearch Fullとして使えない。リポジトリルートで次を実行する。

```powershell
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
& $python -B tools/quality.py --research-group research-candidate-c
```

このコマンドは通常Fullの全工程に加えて、`research-candidate-c` suiteの資産preflightと登録テストを実行し、`scope=research-full` の `evaluation_results/quality-*/quality.json` を作る。成功時に表示された `quality.json` の親ディレクトリを設定の `quality.report` に記録する。

起動・再開・登録時には `tools.quality.verify_quality_report` が、Research Full scope、必須工程の成功、`model_errors=[]`、現在のsource fingerprint、manifest資産hashと実bytes、suite test evidence、publicationを照合する。品質証拠のsource bytesが1つでも変わった場合は起動を拒否する。証拠を再生成せずに設定のhashだけを書き換えない。

## 4. 事前登録と起動

すべてリポジトリルートで、設定ファイルを `--config` に指定して実行する。

```powershell
$config = 'benchmark_sets/submission_candidate_c/20261217-01.json'
& $python -B -X utf8 -m tools.submission_candidate_c --config $config plan
& $python -B -X utf8 -m tools.submission_candidate_c --config $config register
& $python -B -X utf8 -m tools.submission_candidate_c --config $config launch
```

- `plan` は設定・候補source・凍結ZIP・品質証拠・seed再利用・序盤選択の一致をファイル変更なしで確認する。
- `register` は同じ検証後に `registration.json` とwrapperを排他的に保存する。既存登録と内容が異なる場合は失敗する。
- `launch` は登録を再照合し、`run` を独立Windowsプロセス（detached）として起動してPID・creation time・ログpathを `launch.json` へ保存する。詳細ログは出力先の `logs/` に保存される。
- 二重起動は `launch.lock`、`run.lock`、生存PIDのcreation time照合で拒否する。終了済みPIDの記録は `launch-history/` へ移す。

## 5. 監視・停止・再開

```powershell
& $python -B -X utf8 -m tools.submission_candidate_c --config $config status
& $python -B -X utf8 -m tools.submission_candidate_c --config $config pause
& $python -B -X utf8 -m tools.submission_candidate_c --config $config --resume launch
```

- `status` は登録内容、完了・判断済みpair数、次pair、pause要求、生存PID、pair別判断を返す。
- `pause` は現在のpairを分割せず、pair境界で停止する要求を保存する。
- `resume` 実行（`--resume launch` または `resume`）は登録・source・品質・凍結対象・序盤選択を再照合し、完了済みpairの原証拠を再検証して再利用する。完了pairは再実行しない。
- 環境停止（AC未接続、電源不明、低残量、性能劣化など）では安全に停止し、未完了attemptと停止理由を保存する。AC違反の未完了attemptは自動再試行しない。
- canaryはpairごとに起動時間・CPU絶対値・基準比を検査し、違反が続けば性能劣化として停止する。CPU基準値と結果は `canary-reference.json` と `canary.jsonl` に保存する。

## 6. 集計・再集計・証拠保全

```powershell
& $python -B -X utf8 -m tools.submission_candidate_c --config $config analyze
& $python -B -X utf8 -m tools.submission_candidate_c --config $config verify-analysis
& $python -B -X utf8 -m tools.submission_candidate_c --config $config inventory
& $python -B -X utf8 -m tools.submission_candidate_c --config $config verify-inventory
& $python -B -X utf8 -m tools.submission_candidate_c --config $config archive
& $python -B -X utf8 -m tools.submission_candidate_c --config $config verify-archive
```

- `analyze` は全pairの原証拠を再検証し、全8軸、統計、環境障害、診断ラベルと実エラー件数を `analysis.json` と `analysis.md` へ保存する。
- `verify-analysis` は保存済み集計を原証拠から再計算して一致を確認する。不一致は失敗になる。
- `inventory` は出力ファイルのbytesとSHA-256を保存し、`verify-inventory` は破損・欠落・余分なファイルを検出する。
- `archive` は決定的なtar.gzとsidecar記録を作成し、`verify-archive` はアーカイブhashと全メンバーを照合する。

## 7. 未確定のため今回実行しない検証

- 正式な独立評価用母集合・監査・選択manifestの生成と登録（未使用資産を消費しないため）。
- 正式候補の確定、正式`preregistered`設定の作成、正式事前登録、本番launch、100局の取得。
- 実バッテリー・実AC切替・実スタンバイを使った長時間環境検証。今回の安全機構は合成fixtureと単体テストで確認した範囲に限る。
- 凍結Bとの実対局。今回の検証では凍結ZIPのhash・member照合と合成fixtureによる機構検証だけを行う。
