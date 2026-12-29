# Candidate-E 正式評価 起動記録・引き継ぎ（20261229-01）

更新日: 2026-12-29。対象実験: `20261229-01`。正式候補: `eval1b-l4-adap-d3-ekh-m1`（Eval-1B L4評価器・Speed-3 s5 3オプション・`adap-d3-ekh-m1`・TT無効）。状態: 高性能側CPU固定のランナーPID 89868で実行中（記録更新時点で0/50ペア、起動gateと最初のペア `01-e-efc9cae4` のcanaryは通過、同ペアの第1局を実行中、pair checkpoint未確認）。最終判定・凍結・提出は全100局完了後の集計結果に従う。

## 1. 固定条件と事前登録

正式評価の条件は [`20261229-01.json`](../../benchmark_sets/submission_candidate_e/20261229-01.json) と [`Candidate-E 正式評価 運用・集計手順書`](candidate_e_formal_evaluation_procedure.md) に従う。設定と登録内容は起動後に変更しない。

| 項目 | 固定内容 |
|---|---|
| 候補A | `eval1b-l4-adap-d3-ekh-m1`、`reversi_player`、entrypoint `candidate_e.py`、登録source 35ファイル、`bitboard`、`manual-mobility`、`time`、`adap-d3-ekh-m1`、TT容量0（環境変数で上書きしない） |
| 候補A探索 | 内部上限6.5秒、停止余裕0.5秒、新深度余裕1.0秒、応答目標7.0秒、起動期限5.0秒、通常コマンド期限1.0秒、genmove外部期限10.0秒 |
| L4外部資産 | `research_data/eval-1b/fit-100000.json`、366,992 bytes、SHA-256 `584b82be00d83353ec1bf049f7e68bc79f436dee07ac8d78c32bf7c0b3d78dff`（起動時にSHA-256照合） |
| 比較対象B | 凍結Candidate-CのZIP `submissions/candidate-c/ranger-candidate-c-adap-d3-ekh-m1-20261218-2a891a8.zip`、SHA-256 `0e0ac3ce5604684b50ca7b0dbfc5b82575e36c1a80a72c844f95593349c48d91`、7 member |
| Bの扱い | 全`REVERSI_*`を除いて通常既定プロファイル（6.5秒、s5なし）のまま起動し、Candidate-Dから継承したB用アダプターでtraceを接続する。B予算は登録済み6.5秒探索を維持する`none`免除であり、予算検証済みとは扱わない |
| 対局設計 | 独立50開局、先後交換2局で計100局、1ワーカー直列 |
| seed | generation `202612290702`、selection `202612290712`、match `202612290722`、bootstrap `202612290732` |
| 採否基準 | 勝点率55%以上、勝点率の95%区間下限0.5超、平均石差正、平均石差の95%区間下限0超、全8軸verified、安全性違反0。bootstrap 20,000回、信頼水準0.95 |
| 設定SHA-256 | `6d9d6bb2ca920901f53a33853588e93afb11a6a56ea3109132b497fda476a278` |
| 対象commit | `b0b7834e21173e36aa8093cd23d3e6794315ff83` |
| 登録時HEAD | `fdd5e28b4e5124d76ff84638c13bafee15a34e51` |
| 登録SHA-256 | `b4f8502edfd09facb1352ba6b7dd51e443218d663c09299904c6007baa21a399` |
| launcher A SHA-256 | `ba29e44bd62c2b5be77e85b1cbecabc29319d64cb03ed7f7bcd8b24ab9394f70` |
| launcher B SHA-256 | `e984e1935e992e6fa0ea3d6f9736cb31e1f90e485295c34de41d51be8c99e83f`（設定Bの予算免除`target_sha256`と一致） |

独立開局は母集団512件を生成して除外後500件とし、50ペアを選択した。既存case・D4軌道との重複は0件、選択50件の重複case・重複D4は0件である。

- 母集団SHA-256: `48c9146c1e8bd70de49e51b15742282496861ea82dfefb7b8ee1d0cb96e57900`
- population hash: `d574ce39d7aa3136023bccd2f7d8414cd0b560905b541c67aefa66c799c27912`
- 監査SHA-256: `af1a2d1718d79f0af4a56552b72d8e68784d100f51c5b5214a275fbf1b892495`

## 2. 品質証拠と事前検証

### 2.1 Research Full 品質証拠

`research-candidate-e` のResearch Full（`scope=research-full`）は終了コード0、全13工程成功、`model_errors=[]`、pytest成功（1053.66秒）、smoke成功、research_pytest成功だった。現行source fingerprintと一致する証拠は `evaluation_results/quality-9b7a09d573304733a13df3d556f3e6c1/quality.json`（SHA-256 `5a0372759b161bb2ed33ce4bf14a5e7733b376dba3fd30203b8656e5ba2582ef`）で、設定の `quality.report` はこの実行ディレクトリを指す。

初回Research Fullは既存研究資産の文書リンク22件が候補worktreeに無かったためpytestで失敗した。失敗証拠 `evaluation_results/quality-1463d4e5f53e485097c4d9c1f18593a2/` は削除・上書きせず保全し、eval-3 worktreeからgitignoredの既存研究資産をbyte一致で配置した後に再取得した。

### 2.2 Stage B: Game Analysis 回帰（56局面、CPU0固定、TT無効）

| 条件 | タイムアウト（応答目標/外部上限） | 平均時間 | 最大時間 | 平均深度 | NPS | 再生着手一致率 | ピークWorking Set |
|---|---|---|---|---|---|---|---|
| 6.5秒 | 0 / 0 | 4,342.61 ms | 6,175.28 ms | 7.66 | 49,759 | 0.5536 | 36,524,032 bytes |
| 9.0秒 | 0 / 対象外（9.5秒目標） | 6,360.17 ms | 9,000.11 ms | 7.96 | 51,535 | 0.5536 | 36,524,032 bytes |

- 6.5秒結果: `evaluation_results/submission-e/validation/ga/ga_regression_candidate_e_65s.json`（1,455 bytes、SHA-256 `9a5b235390e671f5ec73ee01dc9e9b1df021cf8c03612ce63afa6e2df3c74a9d`）
- 9.0秒結果: `evaluation_results/submission-e/validation/ga/ga_regression_candidate_e_90s.json`（1,423 bytes、SHA-256 `9ccc76b515d43db5278b20d6bc72163ad1fe944bdd0f2048d265cb8daed83bce`）
- 両条件ともGAハッシュ `4a48a874c0a15c495492d5573129f60d9ba4fd1cb138b289a2f69f1e939446c1`、L4モデルハッシュ `584b82be...`、ピークは同一、`pinned_cpu_mask=1` を記録した。

### 2.3 Stage C: 実プロトコル検証（CPU0固定、`name`〜`quit`）

Python 3.13.5（直接CPython）と3.14.11で、実stdin/stdout経由の起動・盤面表示・genmove合法性・終了コード・stderr・ピークWorking Setを確認した。全6ケースが `all_ok=true`、終了コード0、stderr空、合法手（初手 `4 2`）だった。

| ケース | 起動 | genmove | ピークWorking Set |
|---|---|---|---|
| `candidate_e.py` 6.5秒 / Python 3.13.5 | 0.246秒 | 6.175秒 | 31,535,104 bytes |
| `candidate_e.py` 6.5秒 / Python 3.14.11 | 0.201秒 | 6.176秒 | 32,333,824 bytes |
| 9.0秒プロトタイプ / Python 3.13.5 | 0.201秒 | 9.001秒 | 31,379,456 bytes |
| 9.0秒プロトタイプ / Python 3.14.11 | 0.599秒 | 9.001秒 | 31,940,608 bytes |
| Eval-3プレイヤー L4 6.5秒 / Python 3.14.11 | 2.133秒 | 5.454秒 | 44,199,936 bytes |
| Eval-3プレイヤー L4 9.0秒 / Python 3.14.11 | 1.509秒 | 9.002秒 | 43,962,368 bytes |

- 結果: `evaluation_results/submission-e/validation/protocol.json`（13,913 bytes、SHA-256 `fde906dc00ca24c80a8729337b4164a5e442a9d5af5cf6ff83b5be6f09b445d0`）
- 検証スクリプトの初回チェック不具合（相対パス解決・合法手表記・CPUマスク取得）を修正し、初回出力は `evaluation_results/submission-e/validation/protocol_attempt1_checker_bugs.json` として保全した。

### 2.4 開発専用Smoke

開発専用開局 `candidate-b-smoke-population` と開発seed（selection `202612140731`、match `202612140741`、bootstrap `202612140751`）で1ペア2局を実行し、`passed=true`、`verification=verified`、`blockers=[]` だった。両局とも `game_status=complete`、`protocol_status=verified`、`budget_status=verified`（Aは実測予算検証、Bは登録済み6.5秒の免除）で、正式開局・正式seedは使用していない。

- 実行ディレクトリ: `evaluation_results/submission-e/smoke-20261229-174817/`
- `smoke-result.json`: 69 bytes、SHA-256 `96e75c45275a4217ec24563716f57620c24675c1b1bd9cb2a7bc2d463c7ec7f4`
- `input.json`: 11,128 bytes、SHA-256 `cd5e8ef625738457690b8314b88ee95e61dff79f7daa78c49a63e74183953e0a`（`formal_openings_used=false`、L4外部資産hashを記録）
- `report.json`: 1,779,827 bytes、SHA-256 `649f3c96d92277ba2240bc56829a3fdedafa73f335552c711925960e3808fa41`
- `environment.json`: 56,229 bytes、SHA-256 `f2ce89ba0db88526c4c54bc6d5889a26d85d3ec3423b8820bee45187e9e9b4c4`
- A: 1勝1敗、genmove 52手、平均4.379秒、最大6.178秒、探索計測verified（通常探索最大6.175秒）。B: 1勝1敗、genmove 52手、平均4.394秒、最大6.179秒、探索計測は免除。

## 3. 事前登録と本番起動

`plan` は `ready=true` を返した。`register` は設定・候補A source hash・L4外部資産・凍結ZIP member hash・Research Full証拠・序盤選択・seed未使用・予算設定を再照合し、`registration.json`（45,326 bytes、SHA-256 `b4f8502edfd09facb1352ba6b7dd51e443218d663c09299904c6007baa21a399`）とlauncherを保存した。登録時刻は `2026-12-29T08:58:54.464243+00:00`（2026-12-29 17:58:54 JST）。

### 3.1 停止・再開履歴とCPU配置の切り分け

初回から3回目の起動はプロセスaffinityを限定せず全18論理CPUを許可して実行し、いずれも事前登録済みcanaryの基準比またはCPU絶対上限で安全停止した。0/50ペア、pair未作成であり、停止記録・ログ・canary行・launch履歴はすべて保全した。

| 起動 | PID | 開始（UTC） | 終了・状態 | 理由・主なcanary値 |
|---|---|---|---|---|
| 1 | 34240 | `2026-12-29T08:59:39.518884+00:00` | `2026-12-29T09:01:14.273599+00:00` `stopped_safely` | `performance_degraded: reference cpu_slow`。参照4試行の中央値は0.0701146、0.0638635、0.0242383、0.0561987秒で、0.05秒以下が3件に届かなかった。`stop-5e2a85ca18.json` |
| 2 | 66740 | `2026-12-29T09:03:41.364776+00:00` | `2026-12-29T09:06:50.690337+00:00` `stopped_safely` | `performance_degraded: cpu_slow_relative`。参照は0.0556648、0.0492728、0.0187217、0.0184806秒から3件採用し中央値0.0187217秒で固定。startupは0.0173562秒で通過したが、pair `01-e-efc9cae4` の4試行が0.0495976、0.0494725、0.0696135、0.0496604秒で基準比違反。`stop-78c61cfda7.json` |
| 3 | 87076 | `2026-12-29T09:11:20.097706+00:00` | `2026-12-29T09:12:54.685560+00:00` `stopped_safely` | `performance_degraded: cpu_slow`。既存参照（中央値0.0187217秒）に対するstartup 4試行が0.0587875、0.0503349、0.0495793、0.050108秒でCPU絶対上限違反。`stop-c55574030a.json` |
| 4 | 89868 | `2026-12-29T09:17:46.997790+00:00`（作成`2026-12-29T09:17:30.773309+00:00`） | `running`（記録更新時点） | 後述の高性能側CPU固定wrapperから再開。startupは試行1の0.0481935秒（基準比違反）の後、30秒後の試行2が0.0194155秒で通過。pair `01-e-efc9cae4` は試行1が0.0209184秒で通過。 |

CPUはIntel Core Ultra 5 125H（14コア・18論理CPU、P-core 4・E-core 8・LP E-core 2）である。起動前の切り分けとして論理CPUごとに既存の90,000回整数処理プローブ5標本の中央値を測ると、論理CPU 0、1、10〜15の8個が0.0188〜0.0195秒、2〜9の8個が0.0683〜0.0874秒、16〜17の2個が0.0558〜0.0561秒だった。既存の[環境校正](environment_calibration/20261214_environment_calibration.md)が記録したWindows CPU SetのEfficiencyClass 1（高性能側4物理コア相当、8論理CPU）と整合し、maskは `0xFC03`（10進64515）となる。同じく既存の[Phase 9e報告](20261128_phase9e_ntuple_bitboard.md)や[Phase 9b報告](20261125_phase9b_depth.md)でも検証プロセスの子孫へ同じmask 64515を適用した実績がある。

そこでcanaryのCPU上限0.05秒・参照中央値比2倍・起動上限3秒は変更せず、候補A・比較対象B・referee・canaryの全プロセスへ同じ高性能側mask 64515を継承させる起動wrapper `evaluation_results/submission-e/validation/resume_pinned.py` を用意した。wrapperは自分自身に `SetProcessAffinityMask(0xFC03)` を設定してから `tools.submission_candidate_e` を起動する。固定後のPID 89868、ランナーが起動した最初のペアの両プレイヤーPID 63616・76924の `GetProcessAffinityMask` はすべて64515、優先度はNormal（32）だった。固定後も最初のstartup canary試行が0.0481935秒で基準比違反になったが、事前登録済みretry（30秒後）で0.0194155秒となって通過した。固定後も一時的な基準比超過が起こり得るため、停止時は閾値を変えず同じwrapperから再開する。

### 3.2 現在の起動（PID 89868）

| 項目 | 値 |
|---|---|
| PID | 89868 |
| Windowsプロセス作成時刻 | 2026-12-29 18:17:30 JST（UTC `2026-12-29T09:17:30.773309+00:00`） |
| creation time識別子 | `134430094507733094` |
| `launch.json` の `started_at` | `2026-12-29T09:17:46.997790+00:00` |
| ログ | `evaluation_results/submission-e/20261229-01/logs/run-20261229-181730-9b3847.log`（実行中は0 bytes） |
| 実行argv | 固定affinity wrapper経由の直接CPython 3.13.5 `-B -X utf8 -m tools.submission_candidate_e --config <絶対path> resume` |
| affinity mask | ランナー・プレイヤー子プロセスとも `64515`（`0xFC03`）、優先度Normal |
| `launch.json` | 890 bytes、SHA-256 `5827cec77f3c8150e0d73862ec6edb32c73b8be5d8d4070649c9e4168d83f221` |
| 環境記録 | 電源 `ac`、バッテリー80%、省電力なし。電源プラン `Reversi Measurement`、メモリ合計33,630,310,400 bytes・空き16,509,145,088 bytes（初回起動時点） |
| 実行時状態 | `run-state.json`: `status=running`、`current_pair=01-e-efc9cae4`、`completed_pairs=0`、`updated_at=2026-12-29T09:17:47.013158+00:00` |
| canary基準 | `canary-reference.json` は再利用し、samples `[0.0492728, 0.0187217, 0.0184806]`、中央値 `0.0187217` 秒 |
| 最初のペア | `pairs/01-e-efc9cae4/attempt-0/.../input.json` と `opening.json` を作成。09:18:54 UTCにプレイヤー子プロセス2件（PID 63616・76924）を確認。pair_resolution.json は未作成 |

再開CLIは固定wrapperを子プロセスとして起動し、wrapperは自分にmask 64515を設定してからランナーCLIを起動する。ランナーはさらにdetachedの本体PID 89868を生成するが、affinityは継承される。起動後にPID 89868と子プレイヤーのmaskを確認し、`run-state.json` が `running`、`launch.json` と `registration.json` のハッシュが登録値と一致すること、実行中プロセスが1つだけであることを確認した。二重起動は行っていない。本番出力先は `evaluation_results/submission-e/20261229-01/` である。

最初のpair checkpoint（`pairs/01-e-efc9cae4/pair_resolution.json` と選択attemptの `complete.json`・`report.json`）は次の監視コマンドで完了を確認する。確認まで100局全体の完了・採否判定とは区別する。

```powershell
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
$config = 'benchmark_sets/submission_candidate_e/20261229-01.json'
& $python -B -X utf8 -m tools.submission_candidate_e --config $config status
```

## 4. 引き継ぎ手順

作業ディレクトリはCandidate-E専用worktree `evaluation_results/worktrees/candidate-e`（ブランチ `research/candidate-e`）である。実行中は登録対象のsource・設定・凍結資産・L4外部資産を変更しない。性能測定中のQuality Full・pytest・重い並行処理を避け、LLMセッション内で長時間ポーリングせず、独立プロセスの完了を待つ。

1. 状態確認: 上記 `--config ... status` で `live`、完了・判断済みpair数、次pair、pause要求、pair別判断を確認する。`run-state.json` と `logs/run-*.log`、`pairs/<pair-key>/pair_resolution.json`、`canary.jsonl` を確認する。
2. pause・再開: 計画停止は `--config ... pause` でpair境界まで待つ。再開は固定affinity wrapper `& $python -B -X utf8 evaluation_results/submission-e/validation/resume_pinned.py --config $config --resume launch` を使い、起動後に `launch.json` のPIDと子孫のmask 64515を確認する。再開は登録・source・品質・凍結対象・L4資産・序盤選択を再照合し、完了済みpairの原証拠を再検証して再利用する。完了pairは再実行しない。AC違反など自動再試行不可の未完了attemptがある場合は新experimentを事前登録し、旧experimentの原証拠を保全する。
3. 直列実行の監視: `launch.json` のPID（記録更新時点は89868）の生存、`GetProcessAffinityMask` が64515であること、`status` の `live` を照合する。プロセスが終了した場合は `run-state.json` の `status`（`completed`／`stopped_safely` など）、`launch-end.json`、`stop-*.json`、`logs/` を確認する。PID不在だけで成功と判定しない。
4. 全50ペア完了後、worktreeで `analyze` → `verify-analysis` → `inventory` → `verify-inventory` → `archive` → `verify-archive` を順に実行する。各終了コード、`verified=true`、`analysis.json` の `criterion`・`qualified`、`statistics`、`pair_status_counts`、`fault_labels`・`real_error_count`、8軸の集計を確認する。
5. 採否: 事前登録基準を全項目満たした場合のみCandidate-Eとして採用し、別ブランチで6.5秒版・9.0秒版の提出ZIPを生成・展開検証する。L4重みJSONを同一bytesで含める必要がある。未達なら `not_qualified` として正式採用・凍結・ZIP生成を行わず、原証拠と残課題を保全する。
6. 最終工程: 最終ソース確定後に直接CPython 3.13.5で `python -B tools/quality.py`（Quality Full）と `research-candidate-e` Research Fullを実行し、失敗証拠を保全する。報告書・運用/引き継ぎ文書・`docs/開発計画.md`・`docs/研究ロードマップ.md` を更新し、日本語コミット後、公開確認の上でpushする。大学提出サーバーへの本番アップロードは行わない。

- 運用・集計手順: [`candidate_e_formal_evaluation_procedure.md`](candidate_e_formal_evaluation_procedure.md)
- 実行設定: [`20261229-01.json`](../../benchmark_sets/submission_candidate_e/20261229-01.json)
- 原証拠出力先: `evaluation_results/submission-e/20261229-01/`
- 登録・起動記録: `registration.json`、`launch.json`、`run-state.json`、`launch.lock`、`run.lock`、`launchers/`、`logs/`

## 5. 未確認・未実施（記録更新時点）

- 100局の完了、正式集計、採否判定、正式採用・凍結、提出ZIP生成は未実施である。最初のpair checkpointも記録更新時点では未完了である。固定affinityでも一時的なcanary基準比超過は起こり得るため、停止時は閾値を変えず同じwrapperから再開し、停止記録を保全する。
- 9秒版は別研究条件として維持し、6.5秒正式比較へ混在させていない。9秒版のentrypointは検証補助用プロトタイプであり、追跡sourceには追加していない。採用時の9秒版ZIP用実行経路はStage Eで確定する。
- 最終ソース確定後のQuality Fullは未実行である。Research Fullは現行source fingerprintで取得済み。
- 大学提出サーバー（Python 3.14、1コア、2GB、ネットワーク不可、ZIP 100MB）での実機検証は未確認である。Stage CのPython 3.14.11実プロトコル検証はローカル環境での確認である。
- commitはCandidate-E作業ブランチに限定し、pushは未実施である。
