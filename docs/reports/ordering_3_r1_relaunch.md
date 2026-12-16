# Ordering-3 R1再実行：品質ゲート・性能canary・Stage検証

## 1. 目的と位置づけ

2026-12-16のOrdering-3本番 `20261216-03` は、60ペア中34ペアだけが適格で、26ペアが診断となった。原因を特定できないまま起動期限を延長せず、同じAI・探索・開局・seed条件を新しい実験ID `20261216-04` で再実行する。本書は、再実行の事前登録、恒久対策、本番前Stage検証、および本番起動状態を記録する。

Ordering-3は開発用の棋力スクリーニングであり、Candidate-Cの正式な独立評価ではない。`20261216-04` の結果だけで提出版へ採用しない。正式採用には、別の独立した事前登録、未使用の独立序盤、独立seed、固定相手、実機制約を含む評価が必要である。本書の品質ゲートPASSも、正式なAI評価資格や強さの証明ではない。

## 2. 初回本番 `20261216-03` の事故

- 実行: 2026-12-16 06:29:55〜12:12:38 JST（約5.12時間）
- 予定60ペア、適格34ペア、診断26ペア
- 実エラー記録45件: `name` timeout 43件（A=32、B=11）、`result` timeout 1件、`genmove` 異常終了1件（B）
- 成功時の`name`はpair 49以降約0.33秒、劣化時は4.5〜5.4秒で5秒期限に張り付いた
- CPU校正のpair中央値: 最初の48ペア58.9〜132.2ms、最後の12ペア17.7〜31.0ms
- 10:43:37 JSTのKernel-Power 507/566（sleep/resume）後に性能が戻った
- 全pairでAC接続、`power_saver=false`、メモリ不足なし。Defender quick scanは実行中に未実施。C:はNVMeでHealthy

診断ペアは26ペアだけで、失敗を既存の適格ペアと結合していない。`20261216-03`の全原証拠は `evaluation_results/ordering-3/20261216-03/` に保全し、成功した棋力評価として扱わない。診断26ペアだけを再試行せず、`20261216-04`で60ペアを原則すべて再取得する。

### 2.1 原因の状態

20261216-03の性能劣化を引き起こした最終トリガは特定していない。sleep/resumeとの時間的相関はあるが、因果を確定していない。したがって、原因を修正したとは扱わない。今回実装したのは、同じ劣化が再発したときに、pairを開始する前に検出して停止する機構である。

2026-12-16のStage Aでは、バッテリー駆動（AC未接続、残量21%、放電中、推定47分）で100回中2回、CPU中央値が50msを超えた（50.09ms、57.49ms）。AC接続後に同じ100回を再測定すると0回超過（中央値16.57ms、最大33.0ms）だった。これはStage Aの直前に観測したバッテリー駆動の影響であり、20261216-03のAC接続時の劣化原因そのものを説明しない。両者を混同しない。

### 2.2 品質Full失敗との区別

初回の品質Full失敗は、性能劣化とは別の原因だった。`tests/test_environment_calibration_measure.py` と `tests/test_submission_candidate_b_setup.py` の3テストが、リポジトリ外の絶対パス（`sb/submissions/...`、`submission-b/...`）を直接参照し、`reversi` のimportにも失敗していた。これはテストの資産解決の問題であり、AIの探索・棋力の問題ではない。

## 3. 恒久対策

### 3.1 共有アセット解決

`tools/research_assets.py` を追加し、次の順で研究資産を解決する。

1. 環境変数 `REVERSI_RESEARCH_ASSETS`
2. 外部の正規配置
3. リポジトリ内 `evaluation_results/` ミラー

各資産は登録hashと照合し、不一致は明示エラーにする。`tools/submission_candidate_b_setup.py`、`tools/environment_calibration_measure.py`、`tools/environment_reliability_measure.py` を共有解決へ移行した。これにより、絶対パス依存のテスト失敗を、検査の削除・skip・閾値緩和なしで解消した。

### 3.2 品質Fullの必須化

Ordering-3の起動とpair前検査で、品質Fullの証拠を必須にした。`quality.json` の `passed=true`、全stepの`passed`と`exit_code=0`、`model_errors=[]`、`source_hashes == source_hashes_end`、現在の全source bytesとのhash一致を確認する。品質レポートは `evaluation_results/quality-*` 配下に限定する。

今回の品質Fullは `evaluation_results/quality-76e0b249f5f949a6921f1f4b9355500e/quality.json` に保存した。11工程すべてPASS、`model_errors=[]`、source 131件の前後hashが一致し、現在bytesとも一致した。対象は `2ebf577eb293b35c0fb30e730250184429914f81` のコードと、その時点のテスト・契約文書を含む。

### 3.3 pair前の起動canaryと絶対CPU校正

各pairの前に、実wrapperを起動して`name`応答までの時間とCPU校正を測る。canary条件は次のとおりで、設定ファイルに事前登録し、`_validate_canary` が完全一致を要求する。緩和は拒否される。

| 条件 | 値 |
|---|---:|
| 起動上限 | 3.0秒 |
| CPU中央値の絶対上限 | 50ms |
| 基準CPU中央値に対する倍率 | 2.0倍 |
| 再試行 | 3回（初回+3） |
| 再試行間隔 | 30秒 |

起動期限5秒は延長しない。劣化は期限延長ではなく、canaryで検出して停止する。正常時と劣化時の実測差（正常18〜31ms、劣化59〜132ms）に基づく。

### 3.4 診断表示の分離

分析JSONへ `fault_labels` と `error_records` を追加し、`analysis.md` の「診断ペア」「faultラベル延べ」「実エラー記録」を分離した。初回の「プロトコル異常104件」は26診断ペア×4 faultラベルの延べ数であり、実エラー45件と混同しない。

### 3.5 一時停止後の再開

canary違反が一過性の場合、30秒間隔で最大3回再試行し、回復すればそのままpairを続行する。劣化が続く場合は `performance_degraded` としてpair前に停止し、実行プロセスは `status=paused`、`pause-ack.json` を保存して終了する。自動復帰・自動再起動のsupervisorは実装していない。

運用者が環境を確認した後、次のコマンドで手動再開する。

```powershell
python -B -m tools.ordering_3 resume --config configs/ordering_3/20261216-04.json --mode production
```

再開時も既存の `canary-reference.json` を使い、次のpair前にcanaryを再実行する。まだ劣化していれば、再び再試行後にpauseする。したがって、自動回復は「一過性のスパイクを再試行で吸収する」範囲だけであり、持続的な劣化からの自動復帰はない。再開には運用者の操作が必要である。

## 4. R1の設計

- 本番実験ID: `20261216-04`
- Smoke実験ID: `20261216-05`
- Stage DトライアルID: `20261216-06`
- 本番設定: `configs/ordering_3/20261216-04.json`
- トライアル設定: `configs/ordering_3/20261216-06-trial.json`
- 本番出力: `evaluation_results/ordering-3/20261216-04`
- コードcommit: `2ebf577eb293b35c0fb30e730250184429914f81`
- 設定commit: `d1dbc645e6c48c851d572ac0a46370c70857bb29`
- 品質レポート: `evaluation_results/quality-76e0b249f5f949a6921f1f4b9355500e`

固定条件は、`manual-mobility`（W0、重み `[100, 32, 5, -6, 25, -35, -12, 0]`）、Bitboard、Alpha-Beta、TT無効、内部探索6.5秒、応答目標7秒、genmove期限10秒、起動期限5秒、通常コマンド期限1秒、1ワーカー、同一開局の先後交換である。

比較は次の5組を各12ペア、計60ペア（120局）とする。

| ID | A（focus） | B（reference） |
|---|---|---|
| s1 | static | killer |
| s2 | static | killer-history |
| s3 | static | adap-int-ekh-m1 |
| s4 | static | adap-d3-ekh-m1 |
| s5 | adap-int-ekh-m1 | adap-d3-ekh-m1 |

主端点は適格ペア単位のfocus勝ち点率の平均で、勝ち1・引き分け0.5・負け0、95%区間はペア単位のpercentile bootstrap（20,000回）とする。適格条件は、report integrity errorなし、gameplayとcoverageの検証済み、両局がcomplete/verified、色交換済み、異常終了なしである。診断ペアは原証拠を保全し、主推定から除外する。

開局は `benchmark_sets/ordering_3/20261216-01.json` の開発用12ペアを使う。Ordering-3は開発スクリーニングであり、正式独立評価用の未使用開局・seedを流用しない。`20261216-03` と同じ開発benchmarkを使うが、これはR1の比較可能性を優先した再実行であり、独立評価の代用ではない。

## 5. 本番前Stage検証

### Stage A: 起動ストレス

AC接続後、実wrapperを100回起動した。起動中央値0.189秒、p95 0.226秒、最大0.242秒。CPU中央値16.57ms、p95 28.23ms、最大33.01ms。50ms超過0回、起動3秒超過0回。証拠は `evaluation_results/ordering-3/20261216-04-preflight/stress-ac1.json` と `stress-ac1.jsonl`。

バッテリー駆動時の `stress.json` は、AC未接続の証拠として保全し、本番条件の判定には使わない。

### Stage B: canaryゲート連続実行

本番と同じ `_performance_gate` を10回、60秒間隔で実行した。10/10でpauseなし。起動中央値0.210秒、最大0.240秒。CPU中央値16.84ms、p95 31.16ms、最大31.70ms。証拠は `evaluation_results/ordering-3/20261216-04-preflight/gate-b1/gate-b1.json` と `canary.jsonl`。

### Stage C: Smoke 2ペア

`20261216-05`として、本番と同じ設定からSmoke 2ペア（s3、s4）を独立プロセスで実行した。結果は2/2適格、診断0、エラー0、fault 0だった。所要時間は合計990.2秒で、ペア別は449.77秒、452.16秒だった。canaryは基準3件とpair前2件の計5件で、違反0、起動最大0.405秒、CPU最大30.81msだった。応答の最大は6.178秒で、7秒超過は0件だった。

Smokeは各matchup 1ペアだけなので、分析上の `focus_noninferiority_supported` などのラベルは採否判断に使わない。ここでは、登録、pair取得、検証、永続化、canary、分析出力が本番設定で動くことを確認した。証拠は `evaluation_results/ordering-3/20261216-05` に保存した。

### Stage D: 連続実対局トライアル

`20261216-06`として、本番と同じ60ペアスケジュールを独立プロセスで起動した。2適格ペアで監視からpauseを要求する計画だったが、監視の15秒間隔の間に3ペア目が開始され、3ペア目完了後のpair境界で停止した。結果は3/3適格（`01-s1`、`02-s2`、`03-s3`）、診断0、エラー0、fault 0だった。ペア別所要時間は456.8秒、451.6秒、431.6秒で、応答最大は6.179秒、7秒超過は0件だった。canaryは基準3件とpair前3件の計6件で、違反0、起動最大0.404秒、CPU最大29.50msだった。

pause要求は2026-12-16 06:06:54 UTC（15:06:54 JST）に保存され、`pause-ack.json`は06:14:04 UTC（15:14:04 JST）に、完了3ペアを記録して作成された。`run-state.json`は`status=paused`、`stop_reason=operator_pause`、`completed_pairs=["01-s1","02-s2","03-s3"]`である。プロセスは終了し、`stopped.json`はない。証拠は `evaluation_results/ordering-3/20261216-06` に保存した。

トライアルの3ペアはR1の主推定に含めない。`20261216-04`は同じ開発benchmarkの全60ペアをpair 01から再取得する。トライアルは、独立プロセス起動、登録、pair取得、検証、canary、pair境界pause、pause-ackの経路を本番設定で確認するために使う。canaryによる性能pauseの経路は、Stage A/Bの実測と単体テストで別に検証しており、Stage Dのoperator pauseとは区別する。

## 6. 本番起動と監視

本番は2026-12-16 06:15:49 UTC（15:15:49 JST）に、`python -B -m tools.ordering_3 launch --config configs/ordering_3/20261216-04.json --mode production` で独立プロセスとして起動した。起動PIDは20580、出力は `evaluation_results/ordering-3/20261216-04`、ログは `logs/run-20261216-151549-8e5c25.log`、precheckは `logs/precheck-20261216-151549.json` である。

起動時の品質ゲートは `quality-76e0b249f5f949a6921f1f4b9355500e`、source 131件、canary条件は登録どおりだった。予定は60ペア（120局）、1ワーカー、AC接続である。起動後は `run-state.json` が `status=running`、`total_pairs=60` を記録し、pair前にcanaryを実行する。

最初の適格ペアは `01-s1`（opening `bb7ccd8de2af...`、static対killer）で、2026-12-16 06:25:09 UTC（15:25:09 JST）に完了した。ペア結果は `eligible`、エラー0、fault 0、所要455.9秒だった。両局とも結果と全着手が保存され、先後交換されている。focusの勝ち点は黒番勝ち・白番負けの0.5で、1ペアだけの結果を棋力判断に使わない。応答最大は6.177秒、6.5秒超過0、7秒超過0だった。

canaryは基準3件（CPU中央値22.35ms、起動最大0.412秒）と、pair 01前26.28ms、pair 02前28.57msの計5件で、違反0だった。`pair-result.json`、`complete.json`、`elapsed.json`、`first-pair-summary.json` を保存し、`run-state.json` は `completed_pairs=["01-s1"]`、`current_pair="02-s2"`、`status=running` である。起動PID 20580は稼働中で、本番は継続している。

本番プロセスは、最初の適格ペア確認後も継続する。状態確認は次のコマンドで行う。

```powershell
python -B -m tools.ordering_3 status --config configs/ordering_3/20261216-04.json --mode production --json
```

pair境界で停止する場合と、canary劣化で停止した場合の再開は、いずれも次のコマンドを使う。

```powershell
python -B -m tools.ordering_3 resume --config configs/ordering_3/20261216-04.json --mode production
```

完了後の集計は次のコマンドで行う。

```powershell
python -B -m tools.ordering_3 analyze --config configs/ordering_3/20261216-04.json --mode production
```

## 7. 研究契約の遵守

- Ordering-3は開発用の棋力スクリーニングであり、Candidate-Cの正式独立評価ではない。
- 正式独立評価用の未使用開局・seedを、R1の選択や調整に使っていない。
- AI・探索・開局・seed・時間条件は `20261216-03` から変更していない。変更したのは、品質ゲート、canary、診断表示、資産解決である。
- 品質テストの削除・skip・弱体化・閾値緩和で品質Fullを通していない。
- 原因未特定のまま起動期限5秒を延長せず、CPU閾値も引き上げていない。
- 既存の研究成果、未コミット変更、他プロセス、原証拠を変更・削除していない。
- 正式な評価契約、trace、schema、固定baselineは変更していない。

## 8. 残存課題と限界

- `20261216-03` の性能劣化を引き起こした最終トリガは特定していない。sleep/resumeとの時間的相関はあるが、因果は確定していない。今回実装したcanaryは再発の検出・停止機構であり、原因の修正ではない。
- canaryはpairの前だけに実行する。pair中に性能が劣化した場合、`name`・`genmove`のtimeoutや異常終了が起きたpairは診断として原証拠を保存し、自動再試行しない。したがって、canary通過はpair中の全応答を保証しない。
- 本番は最初の適格ペア `01-s1` を確認した時点であり、60ペアの適格性、勝ち点率、95%区間、完了深度は未確定である。現時点の1ペア0.5点を棋力判断に使わない。
- Stage Dのトライアル `20261216-06` は3ペア適格だったが、R1の主推定には含めない。`20261216-04` が全60ペアをpair 01から取得する。
- 品質FullのPASSは、正式なAI評価資格や強さの証明ではない。Candidate-Cの採用には、別の独立した事前登録と未使用序盤・seedによる評価が必要である。
- 本番はAC接続を前提とする。ACが外れた場合やバッテリー残量が停止閾値に達した場合、環境監視がpair境界で停止する。現在はAC接続・充電中である。
- 設定の `amendment.reason` は主な失敗として43件の`name` timeoutと1件の異常終了を要約している。原ログの実エラーは、これに`result` timeout 1件を加えた45件である。完全な内訳は本書2節に記す。

## 9. 再現・監視コマンド

```powershell
# 品質Full（新規のquality-UUIDへ保存）
python -B tools/quality.py

# 設定・品質証拠・source manifest・scheduleの検証
python -B -m tools.ordering_3 check --config configs/ordering_3/20261216-04.json --mode production

# 本番状態
python -B -m tools.ordering_3 status --config configs/ordering_3/20261216-04.json --mode production --json

# pair境界でのpause要求
python -B -m tools.ordering_3 pause --config configs/ordering_3/20261216-04.json --mode production

# pause後の再開（canaryを再実行する）
python -B -m tools.ordering_3 resume --config configs/ordering_3/20261216-04.json --mode production

# 全60ペア完了後の集計
python -B -m tools.ordering_3 analyze --config configs/ordering_3/20261216-04.json --mode production
```
