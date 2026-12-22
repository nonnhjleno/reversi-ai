# Candidate-D 正式評価 起動記録

> 2026-12-21追記: この記録のexperiment `20261221-01` は2026-12-21 20:46:36 JSTにAC電源切断を検知して40/50ペアで安全停止し、原証拠を保全した。新experiment `20261221-02` で再事前登録・起動している。[新しい起動記録](candidate_d_formal_evaluation_launch_20261221-02.md) を参照。以下の本文は`20261221-01`の起動時点の記録として保全する。
>
> 2026-12-22追記: `20261221-02` は50/50ペア・100局を完了し、全ペアが `eligible_final`、全8軸verified、安全性違反0だった。事前登録した採否基準は未達（`not_qualified`）で、正式採用・凍結・提出は未実施である。詳細は[新しい起動記録・評価結果](candidate_d_formal_evaluation_launch_20261221-02.md)にある。

更新日: 2026-12-21。対象実験: `20261221-01`。正式候補: `adap-d3-ekh-m1`（Speed-3 s5・TT無効）。状態: 本番実行中（50ペア中1ペア完了、100局未完了）。

## 1. 固定した条件

対象設定は [`20261221-01.json`](../../benchmark_sets/submission_candidate_d/20261221-01.json) である。設定は `status=preregistered` で登録し、本番起動後に変更していない。

| 項目 | 固定内容 |
|---|---|
| 候補A | `adap-d3-ekh-m1`、`reversi_player`、entrypoint `candidate_d.py`、source hash 28ファイル、`bitboard`、`manual-mobility`、`time`、`adap-d3-ekh-m1`、`tt_capacity=0`を環境変数で上書きしない |
| 候補A探索 | 内部上限6.5秒、停止余裕5%、応答目標7秒、起動期限5.0秒、通常コマンド期限1.0秒、genmove外部期限10.0秒 |
| 比較対象B | 凍結Candidate-CのZIP `sb/submissions/candidate-c/ranger-candidate-c-adap-d3-ekh-m1-20261218-2a891a8.zip`、SHA-256 `0e0ac3ce5604684b50ca7b0dbfc5b82575e36c1a80a72c844f95593349c48d91`、member 7件 |
| 比較対象Bの計測 | 全`REVERSI_*`を除去して凍結版を通常既定profile（6.5秒、s5なし）のまま起動し、D用アダプター経由でtraceを接続する。B予算は既登録6.5秒探索を維持する`none`免除 |
| 対局設計 | 独立50開局、先後交換2局で計100局、1ワーカー直列 |
| 条件 | `profile=confirmatory-time`、`budget_policy=baseline-asymmetric`、信頼水準0.95、bootstrap 20,000回 |
| seed | selection `202612210711`、match `202612210721`、bootstrap `202612210731` |
| 採否基準 | 勝点率55%以上、95%区間下限0.5超、平均石差正、平均石差の95%区間下限0超、全8軸verified、安全性違反0 |
| 設定SHA-256 | `c731be2bd2b59d49e199304ed0db531ca6234b9ad8d656d6aa211bb9ce253e6e` |
| 対象commit | `78651505bbd2b2bf60f6683f7846d8bfb33a4db6` |
| 登録時HEAD | `819d62de10e5fe04641c1505c56005dbc64c3e70` |
| D用BアダプターSHA-256 | `6e62a5c1936817744271b0efd5917698d486452f7dab5e9f0ea8bc924808d694` |
| launcher A SHA-256 | `00614a585cc28c07ee6bbf281647316f63ccf210acdb6ce7bac92c9bdc232482` |
| launcher B SHA-256 | `4aba93543a60443a29c5e0d62d40d5305c6b6d1188b55b55083d9eb3f2134030` |

launcher BのSHA-256は、設定Bの予算免除対象`target_sha256`と一致している。Bの予算免除は計測対象の既登録6.5秒探索を維持するための扱いであり、予算検証済みと同一視しない。Aの予算はtraceで実測検証する。

独立開局は新規experiment ID `20261221-01`で生成・監査し、母集団507件から50件を選択した。選択50件と既存のcase・D4軌道との重複は0件である。Held-out母集団・監査・選択manifestの原証拠は `evaluation_results/submission-d/20261221-01/` に保存した。

## 2. 品質証拠・Smoke・登録の確認

- Research Full（`research-candidate-d`、`scope=research-full`）は終了コード0、全13工程PASS、pytest 2,755件成功（1948.64秒）、research suite 2件成功、独立smoke 1件成功、`model_errors=[]`だった。証拠は `evaluation_results/quality-8946585bab1e44b98a45b6c85e69254a/quality.json`、SHA-256 `fb67eb0f74855471c332d5ad2b791a947d0a1cec000607c91849bf77de50db51`。182件のsource fingerprintは登録時の現行sourceと一致した。
- 独立Smokeは `evaluation_results/submission-d/smoke-20261221-150655/` でPASSした。`smoke-result.json`は`passed=true`、`verification=verified`、`blockers=[]`、SHA-256 `96e75c45275a4217ec24563716f57620c24675c1b1bd9cb2a7bc2d463c7ec7f4`。2局とも`game_status=complete`、`protocol_status=verified`、Aの`budget_status=verified`、Bの予算免除とtrace artifactを確認し、環境ブロッカーはなかった。開発専用のSmoke母集団と開発seedだけを使用し、正式開局・正式seedは消費していない。
- 旧Smoke失敗証拠 `evaluation_results/submission-d/smoke-20261221-140730/` と `smoke-20261221-142340/` は削除・上書きせず保全した。
- `plan` は`ready=true`を返した。`register` は設定・候補A source hash・凍結ZIP member hash・Research Full証拠・序盤選択・seed未使用・予算設定を再照合し、`registration.json` を保存した。登録SHA-256は `362bb55cc4f57e70ce65826271e6a5195da13e7ac89697fb054c7676e99c5fb3`、登録時刻は2026-12-21 15:17:09 JST（`2026-12-21T06:17:09.734574+00:00`）。

## 3. 本番起動

`launch` は登録を再照合し、`run` を独立Windowsプロセス（detached）として起動した。起動記録は `evaluation_results/submission-d/20261221-01/launch.json` に保存した。

| 項目 | 値 |
|---|---|
| PID | 40676 |
| プロセス作成時刻（Windows記録） | 2026-12-21 15:17:32 JST |
| launch記録の`started_at` | `2026-12-21T06:17:41.811245+00:00` |
| creation time識別子 | `134423074520797905` |
| ログ | `evaluation_results/submission-d/20261221-01/logs/run-20261221-151732-2ada4f.log` |
| 実行argv | 直接CPython 3.13.5 `-B -X utf8 -m tools.submission_candidate_d --config <絶対path> run` |

起動直前にclean worktreeと`target_commit`の祖先関係を確認し、`launch.json`と`registration.json`のhashを照合した。起動後の`run-state.json`は`status=running`、`current_pair=01-d-1e094c41`を示し、二重起動はなかった。本番実行中は登録対象のsource・設定・凍結資産を変更しない。

## 4. 最初の適格ペアの確認

最初のペア `01-d-1e094c41` は2026-12-21 15:26:43 JSTに `pair_resolution.json` が `status=eligible_final` で確定した。選択attemptは `9ed003cfc78b`、試行は`attempt-0`の1回のみである。

- 永続化された原証拠: `pairs/01-d-1e094c41/attempt-0/01-d-1e094c41/9ed003cfc78b/` 配下の `complete.json`、`elapsed.json`、`environment.json`、`input.json`、`opening.json`、`memory.json`、`report.json`。`complete.json`のhashは各ファイルと一致した。
- 両局は`game_status=complete`、`protocol_status=verified`、`budget_status=verified`、`error=None`、48手で終局した。ペアの実時間は`elapsed.json`で476.5026173秒だった。
- 両局のA予算は`status=verified`、traceイベント189件で、生traceのSHA-256は記録と一致した。Bは`status=exempt`、イベント189件で、trace実体のSHA-256と登録`target_sha256`を確認した。
- `environment.json`は`blockers=[]`、`stop_reason=None`、前後ともAC接続・バッテリー76%・省電力なしだった。
- ペア内の`report.json`は`statistics=available`だが、2局だけの判定のため`performance_criterion=not_met`、`decision=undetermined`と表示される。正式な採否判定は全50ペア・100局を対象とする `analyze` で行う。
- 次のペア `02-d-3a9a1c51` が実行中である。2026-12-21 15:29 JST時点の進捗は完了・判断済み1/50ペア（2/100局）である。

## 5. 終了見込み

Candidate-C本番の実績は50ペアの中央値276.6秒、合計13,870秒（約3.9時間）だった。Candidate-Dの初回ペアはcanary検査を含む実時間476.5秒である。残り49ペアをCandidate-C実績の276.6秒/ペアで単純換算すると約3.8時間、初回ペアと同じ476.5秒/ペアなら約6.5時間となり、2026-12-21 19:00〜22:45 JST頃が目安になる。canary検査、環境停止、再試行、CPU性能の変動で変わるため、完了時刻は保証しない。進捗は `status` で確認する。

## 6. 操作と証拠保全

状態確認、pair境界でのpause、再開、集計のコマンドは [`Candidate-D 正式評価 運用・集計手順書`](candidate_d_formal_evaluation_procedure.md) に記載した。全pairの完了後は、`analyze`、`verify-analysis`、`inventory`、`verify-inventory`、`archive`、`verify-archive` を順に実行し、原証拠を保全する。

## 7. 未確認・未実施

- 100局の完了、正式な統計判定、採用審査、提出候補の凍結、提出は未実施である。最初の適格ペアの完了や部分的な対局結果を採否の根拠にしない。
- 大学提出サーバー（Python 3.14、1コア、2GB、ネットワーク不可、ZIP 100MB）での実機互換性・時間・メモリは未確認である。
- 実バッテリー・AC切替・スタンバイを伴う長時間環境検証は未実施である。本番はAC接続とcanary・環境検査で安全を確認するが、長時間の停電・休止を防ぐものではない。
- 9秒版は別研究条件として維持し、今回の6.5秒正式比較へ混在させていない。
