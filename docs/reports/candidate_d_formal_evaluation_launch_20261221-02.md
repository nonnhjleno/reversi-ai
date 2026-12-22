# Candidate-D 正式評価 起動記録（20261221-02）

更新日: 2026-12-22。対象実験: `20261221-02`。正式候補: `adap-d3-ekh-m1`（Speed-3 s5・TT無効）。状態: 正式評価完了（50/50ペア・100局、全ペア`eligible_final`）。事前登録した採否基準は未達（`not_qualified`）で、正式採用・凍結・提出は未実施。

## 1. 固定した条件

対象設定は [`20261221-02.json`](../../benchmark_sets/submission_candidate_d/20261221-02.json) である。設定は `status=preregistered` で登録し、本番起動後に変更していない。旧experiment `20261221-01` の設定・原証拠は変更していない。

| 項目 | 固定内容 |
|---|---|
| 候補A | `adap-d3-ekh-m1`、`reversi_player`、entrypoint `candidate_d.py`、source hash 28ファイル、`bitboard`、`manual-mobility`、`time`、`adap-d3-ekh-m1`、`tt_capacity=0`を環境変数で上書きしない |
| 候補A探索 | 内部上限6.5秒、停止余裕5%、応答目標7秒、起動期限5.0秒、通常コマンド期限1.0秒、genmove外部期限10.0秒 |
| 比較対象B | 凍結Candidate-CのZIP `sb/submissions/candidate-c/ranger-candidate-c-adap-d3-ekh-m1-20261218-2a891a8.zip`、SHA-256 `0e0ac3ce5604684b50ca7b0dbfc5b82575e36c1a80a72c844f95593349c48d91`、member 7件 |
| 比較対象Bの計測 | 全`REVERSI_*`を除去して凍結版を通常既定profile（6.5秒、s5なし）のまま起動し、D用アダプター経由でtraceを接続する。B予算は既登録6.5秒探索を維持する`none`免除 |
| 対局設計 | 独立50開局、先後交換2局で計100局、1ワーカー直列 |
| 条件 | `profile=confirmatory-time`、`budget_policy=baseline-asymmetric`、信頼水準0.95、bootstrap 20,000回 |
| seed | selection `202612210712`、match `202612210722`、bootstrap `202612210732` |
| 採否基準 | 勝点率55%以上、95%区間下限0.5超、平均石差正、平均石差の95%区間下限0超、全8軸verified、安全性違反0 |
| 設定SHA-256 | `44eb0d2826431258cb7187169b7340fa1faba73bd155eb1af34b20c9feb9de82` |
| 対象commit | `afb0927635bdebd1a46715d1c9e65d1631913702` |
| 登録時HEAD | `806bd2a712971348bfdb6db58b63a499a4993455` |
| D用BアダプターSHA-256 | `6e62a5c1936817744271b0efd5917698d486452f7dab5e9f0ea8bc924808d694` |
| launcher A SHA-256 | `00614a585cc28c07ee6bbf281647316f63ccf210acdb6ce7bac92c9bdc232482` |
| launcher B SHA-256 | `4aba93543a60443a29c5e0d62d40d5305c6b6d1188b55b55083d9eb3f2134030` |

launcher BのSHA-256は、設定Bの予算免除対象`target_sha256`と一致している。Bの予算免除は計測対象の既登録6.5秒探索を維持するための扱いであり、予算検証済みと同一視しない。Aの予算はtraceで実測検証する。

独立開局は新規experiment ID `20261221-02`で生成・監査し、母集団507件から50件を選択した。選択50件は旧experiment `20261221-01`の選択済み50件・適格母集団、既存のcase・D4軌道のいずれとも重複が0件である。Held-out母集団・監査・選択manifestの原証拠は `evaluation_results/submission-d/20261221-02/` に保存した。

- 母集団SHA-256: `fc385effd4a33b411a6df88a284f92d037ea61c85d513aa9546ddc1219ded9a4`
- population hash: `bf4b7f5ce5ce7da3a885dca7062be8bbae87ed3f25e1fa3eb91c56a6b04b61fa`
- 監査SHA-256: `ef16b16d068794e76645b343c59b9f84dea32f7c7f8ead51c674eeabab13d46d`
- 選択50件（`selection_manifest`）、size 507、sample_size 50

## 2. 経緯

旧experiment `20261221-01` は2026-12-21に正式評価を開始し、40/50ペアを完了した。41ペア目 `41-d-3eef302c` の実行中にAC電源切断を検知して20:46:36 JSTに安全停止し、未完了attemptが`ac_power_required`違反として保存された。このattemptは自動再試行不可（`incomplete_attempt_ac_violation_not_retryable`）であり、旧experimentは再開できない。旧experimentの設定・品質証拠・完了40ペア・未完了attemptはすべて保全し、旧設定を変更せず、未使用の独立開局と新seedによる新experiment `20261221-02`を改めて事前登録・起動した。

## 3. 品質証拠・Smoke・登録の確認

- Research Full（`research-candidate-d`、`scope=research-full`）は終了コード0、全13工程PASS、pytest 2,756件成功（2083.76秒）、research suite 2件成功、独立smoke 1件成功、`model_errors=[]`だった。工程の`exit_code`は全件0である。証拠は `evaluation_results/quality-a57e66fbc9a9433d85ac39477f33998c/quality.json`、SHA-256 `1873d3fcd275b40123037c6c8e95c2c5da222ddce530a5f08a903d016feaa111`。182件のsource fingerprintは登録時の現行sourceと一致した。
- 独立Smokeは維持対象の `evaluation_results/submission-d/smoke-20261221-150655/` がPASSした。`smoke-result.json`は`passed=true`、`verification=verified`、`blockers=[]`、SHA-256 `96e75c45275a4217ec24563716f57620c24675c1b1bd9cb2a7bc2d463c7ec7f4`。2局とも`game_status=complete`、`protocol_status=verified`、Aの`budget_status=verified`、Bの予算免除とtrace artifactを確認し、環境ブロッカーはなかった。開発専用のSmoke母集団と開発seedだけを使用し、正式開局・正式seedは消費していない。`20261221-02`は候補A・凍結Candidate-Cの資産・条件が旧experimentと同一であるため新規Smokeは再実行せず、この結果を参照した。
- 旧Smoke失敗証拠 `evaluation_results/submission-d/smoke-20261221-140730/` と `smoke-20261221-142340/` は削除・上書きせず保全した。
- `plan` は`ready=true`を返した。`register` は設定・候補A source hash・凍結ZIP member hash・Research Full証拠・序盤選択・seed未使用・予算設定を再照合し、`registration.json` を保存した。登録SHA-256は `e8be44c7198715b3964aafab5c0abf068ccd3fbe7e3086b156175448fee5e5d6`、登録時刻は2026-12-21 23:47:41 JST（`2026-12-21T14:47:41.867127+00:00`）。

## 4. 本番起動

`launch` は登録を再照合し、`run` を独立Windowsプロセス（detached）として起動した。起動記録は `evaluation_results/submission-d/20261221-02/launch.json`（SHA-256 `6b0e2b936b4d5364da7d29952b1474bce9e53d01b1e923c3e56b168243b3fae4`）に保存した。終了後の現在は同じ内容のまま `evaluation_results/submission-d/20261221-02/launch-history/launch-763b63b607.json` に移動している。

| 項目 | 値 |
|---|---|
| PID | 12124 |
| プロセス作成時刻（Windows記録） | 2026-12-21 23:47:55 JST |
| launch記録の`started_at` | `2026-12-21T14:48:05.749063+00:00` |
| creation time識別子 | `134423380753742768` |
| ログ | `evaluation_results/submission-d/20261221-02/logs/run-20261221-234755-70586e.log` |
| 実行argv | 直接CPython 3.13.5 `-B -X utf8 -m tools.submission_candidate_d --config <絶対path> run` |

起動直前にclean worktreeと`target_commit`の祖先関係を確認し、`launch.json`と`registration.json`のhashを照合した。電源状態はAC接続・バッテリー77%・省電力なしだった。起動後の`run-state.json`は`status=running`、`current_pair=01-d-c9494489`を示し、二重起動はなかった。本番実行中は登録対象のsource・設定・凍結資産を変更しない。

## 5. 進捗と完了

起動直後は完了0/50ペアで、最初のペア `01-d-c9494489` から直列実行した。最後のペア `50-d-7ca9e05b` まで含め、2026-12-22 06:38:49 JST（`2026-12-21T21:38:49.111391+00:00`）に全50ペア・100局を完了した。`run-state.json` は `status=completed`、`completed_pairs=50`、`current_pair=null` を記録し、`launch-end.json` は `status=completed`、`completed_pairs=50` を記録した。全50ペアの `pair_resolution.json` は `status=eligible_final` で、停止記録 `stop-*.json` はない。実行時間はlaunch記録の `started_at` から終了まで6時間50分43秒だった。進捗は `status` で確認できる。

## 6. 正式集計結果

2026-12-22に `analyze`、`verify-analysis`、`inventory`、`verify-inventory`、`archive`、`verify-archive` を順に実行し、すべて終了コード0で成功した。`verify-analysis` は `verified=true`、`verify-inventory` は `verified=true`（1,080ファイル）、`verify-archive` は `verified=true`（1,081メンバー）を返した。

事前登録した採否基準に対する結果は次のとおりで、`status=not_qualified`、`qualified=false` だった。

| 基準 | 実測 | 判定 |
|---|---|---|
| 勝点率55%以上 | 0.535（53.5%、100局で52勝45敗3分） | 未達 |
| 勝点率の95%区間下限が0.5超 | 0.470（95%区間[0.47, 0.605]） | 未達 |
| 平均石差が正 | 2.98 | 達成 |
| 平均石差の95%区間下限が0超 | -0.03（95%区間[-0.03, 6.02]） | 未達 |
| 全8軸verified | 50ペア・100局すべてで8軸verified | 達成 |
| 安全性違反0 | `environment_faults=[]`、実エラー0件 | 達成 |

- 統計はbootstrap 20,000回、信頼水準0.95、単位は開局ペアで、seedは事前登録した `202612210732` を使った。`pair_count=50`、`invalid_pairs={}` である。`statistics` 内の `result_scope=arithmetic_only` と `formal_eligibility=not_assessed` は統計計算部分の範囲を示す注記であり、採否の判定は全原証拠の検証後の `criterion` と `qualified` で行った。
- ペア別スコアの内訳は1.00が7ペア、0.75が2ペア、0.50が36ペア、0.25が1ペア、0.00が4ペアだった。
- 診断は `pair_status_counts={"eligible_final": 50}`、`retry_causes={}`、`fault_labels` が `environment:cpu_unstable` 15件、`real_error_count=0` だった。`cpu_unstable` は既存の判定コードで安全性違反から除かれるCPU変動ラベルであり、ほかの環境ブロッカーと実エラーは記録されていない。
- 4つの棋力基準のうち平均石差の正だけを満たし、残り3基準が未達だった。Candidate-Dは事前登録した採否基準を満たさず、正式採用・凍結・提出は行っていない。凍結Candidate-Cと条件・閾値は変更していない。
- AI子プロセスのピークRSSは `memory.json` で未取得（`ai_process_peak_rss_bytes=null`）であり、メモリ制限への適合はこの評価では確認していない。

保存した証拠は次のとおりである。

- `evaluation_results/submission-d/20261221-02/analysis.json`: 63,647 bytes、SHA-256 `9555f67b9bec303ab79c2e8f10172cfaa46904a462ccdd6ab21c9ad74dd45b10`
- `evaluation_results/submission-d/20261221-02/analysis.md`: 1,265 bytes、SHA-256 `f6ab63d35fe8e7a33198ecf949eeded964c3a4d1b06d811f59379d2a3a08ad90`
- `evaluation_results/submission-d/20261221-02/evidence-inventory.json`: 219,944 bytes、SHA-256 `7a6d5fc49c0f95697a1e18ffd4c8613b3c9bc0f53dbae32ba60e0eeb68bea006`（1,080ファイル、合計168,966,138 bytes）
- `evaluation_results/submission-d/20261221-02-evidence.tar.gz`: 9,131,887 bytes、SHA-256 `55765b6e61a5f81773eb6d25bfb484b5cb94cdeadef6e2b80af7f32291bb38ca`（1,081メンバー）
- `evaluation_results/submission-d/20261221-02-evidence-archive.json`: 397 bytes、SHA-256 `b62b45a54f0359a6aa7560ac6548a4de63951e7a2a250208ddd1dd550d28e678`

## 7. 旧experiment `20261221-01` の安全停止と原証拠保全

旧experiment `20261221-01` は2026-12-21 15:17:09 JSTに事前登録し、15:17:32 JSTにPID 40676・creation time `134423074520797905`で本番起動した。元の起動記録は [`candidate_d_formal_evaluation_launch.md`](candidate_d_formal_evaluation_launch.md) に保全している。

- 旧設定SHA-256: `c731be2bd2b59d49e199304ed0db531ca6234b9ad8d656d6aa211bb9ce253e6e`
- 旧登録SHA-256: `362bb55cc4f57e70ce65826271e6a5195da13e7ac89697fb054c7676e99c5fb3`
- 旧target commit: `78651505bbd2b2bf60f6683f7846d8bfb33a4db6`
- 旧ログ: `evaluation_results/submission-d/20261221-01/logs/run-20261221-151732-2ada4f.log`
- 2026-12-21 20:46:33 JST頃にAC接続からバッテリーへ切り替わり、20:46:35 JSTの着手境界で`power.source=battery, ac=0, battery_percent=79`を検知した。20:46:36 JSTに`ac_power_required`で安全停止し、`run-state.json`は`status=stopped_safely`、完了40/50ペア、`current_pair=41-d-3eef302c`を記録した。
- 停止理由は `evaluation_results/submission-d/20261221-01/stop-89d0604eaf.json`（SHA-256 `8d03e8f70c5a46a03f33de7cf366bde63d1308338505c1df3f7d8bcfa837d1a7`）に保存した。未完了attemptは `pairs/41-d-3eef302c/attempt-0/41-d-3eef302c/063ea31f9a3d/` に`environment.json`・`input.json`・`opening.json`・`error.json`を残し、`error.json`は`EnvironmentStop('ac_power_required')`を記録している。
- 旧experimentは`--resume launch`で再開しようとしても、このAC違反の未完了attemptが自動再試行不可のため失敗する。旧完了40ペアと未完了attemptは新experimentの集計に混ぜず、旧experimentの原証拠・ログ・登録・設定・停止記録をすべて変更せず保全する。
- 旧experimentは50ペア未満で正式評価として未完了であり、その部分結果を採否の根拠にしない。

## 8. 操作と証拠保全

状態確認、pair境界でのpause、計画的pause後の再開、集計のコマンドは [`Candidate-D 正式評価 運用・集計手順書`](candidate_d_formal_evaluation_procedure.md) に記載した。対象設定は `benchmark_sets/submission_candidate_d/20261221-02.json` である。全50ペアの完了後に `analyze`、`verify-analysis`、`inventory`、`verify-inventory`、`archive`、`verify-archive` を順に実行し、原証拠とアーカイブを保全した。旧experimentのAC違反停止は `--resume launch` の対象外である。

## 9. 未確認・未実施

- `20261221-02` の100局の完了と正式な統計判定は完了し、結果は `not_qualified` だった。採用審査、正式採用、提出候補の凍結、提出は未実施である。
- AI子プロセスのピークRSSは取得していない（`ai_process_peak_rss_bytes=null`）。実機制約へのメモリ適合は未確認である。
- 大学提出サーバー（Python 3.14、1コア、2GB、ネットワーク不可、ZIP 100MB）での実機互換性・時間・メモリは未確認である。
- 実バッテリー・AC切替・スタンバイを伴う長時間環境検証は未実施である。本番はAC接続とcanary・環境検査で安全を確認するが、長時間の停電・休止を防ぐものではない。
- 9秒版は別研究条件として維持し、今回の6.5秒正式比較へ混在させていない。
