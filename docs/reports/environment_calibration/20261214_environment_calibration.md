# Environment Calibration 実施報告

## 結論

90,000回整数CPU Probe（P0）はAC条件では比較的安定した一方、Battery条件では1.20超過が20標本中2件あり、同じ設定でも電源状態により中央値が15.5%変わった。制御負荷中はP0/P1の中央値上昇は1.20未満だったが、各20標本中7標本がアイドル中央値から1.20を超えた。CPU温度・実クロック・throttlingは取得不能で、負荷原因を特定できていない。

最も重要な結果は、固定深度P2の時間順位と時間制限付き実genmove P3の外部時間順位が対応しなかったこと（AC Spearman ρ=-0.452、Battery ρ=-0.119、各8点）である。MTはP3で概ね6秒の探索期限まで探索し、完了深度・探索ノード数が速度差を表す一方、外部時間は速度比較に向かない。事前登録したプローブ選定基準を満たさないため、P0/P1/P2だけで長時間評価の資格を判定しない。候補を時間制限付き実探索で直接監視し、P0は補助的な異常警報として扱うのが妥当である。

本件はCPU計測の校正であり、勝敗や候補採否の評価ではない。Candidate-A/A2の判定・資格、FのZIP、MTのコード・設定は変更せず、Candidate-A3/Bの本番対局も開始していない。Windowsの電源設定、Affinity、優先度は変更していない。

## 事前登録と証拠

- 実験ID: `20261213-01`。測定前の不成立P3 SmokeとWindows API前段停止を記録し、各修正時に旧登録を保持して改訂した。最終登録はv4、SHA-256 `5764ee379720a32424bcdaf47943b3eb143f0b540e26004f405d1cefb86e0852`。P0-P3本番標本を採る前にv4とソースhashの一致を実行時検証した。
- CPython `3.13.5`。初回AC起動は`GetPriorityClass`のctypes引数型不足でP0前に失敗した。変更後の関連テストを通し、未測定失敗を保持して再開した。
- 位置集合は開発用4局面（12/20/28/36手）と別Smoke用2局面（8/32手）。Candidate-A/A2と過去の登録済み・保存済み履歴とのD4対称重複は0。元のA2監査は59,183履歴orbit、全履歴・benchmarkの除外集合は60,194 orbit。既存source 126件はhash一致、291件は作業領域に現存しないが保存済みA2 orbit台帳で照合した。hash不一致0。
- F凍結ZIP SHA-256 `5f7ab8381d5782149bb2a38e94c10043cc8f7336f00f134c46813b8ca4146196`。MTプロファイルはA2登録どおり、Manual Mobility W0 `[100,32,5,-6,25,-35,-12,0]`、時間優先反復深化、bitboard、static ordering、TT=0。Candidate-A2設定JSON SHA-256 `26f567cc2958e3fc8aae4d5fe9ef799f98b081f526ba3287aeac59522a4296e7`。MT入力source SHA-256は`reversi.py` `57d15b5d6cd341a6ae8fd5a5d3b9a02950278288592e1e7d277b42e068f6bb3a`、`ai_engine.py` `7183233c3f79557f0d83db9cadb1b19d340ca63308f9197a2d781f65b171b35f`、`bitboard.py` `5aa2fefe8d633146a45f0109f2ef47deeb661932df2250263f5328171c239925`、`manual_evaluation.py` `2d39ec7ea91fb03ea8f2a58d3d027ffe61d7d267c86e208b418896202a08494b`、`timed_search.py` `50d33949dc902418b6010d0d2c2995efc75bb0d2b4e8fc879422149dd7c6cfb1`、`search_trace.py` `6741d3f7d4e4af3c9c5313a911c26c00207ef0e0cb612a07f0ff0e2d2f8296c1`、`response_config.json` `092b2c88fdc3c341c3bbb72e88eb8df853135c882a0f8e0f7bd4535ee28526ef`。F/MTの実行設定・残り資産hashも登録JSONとraw inventoryに記録した。R6は再評価していない。
- ACとBatteryは各1回、合計96標本（P0 20、P1 20、P2 24、P3 32）。実測本体はAC 4分02秒、Battery 2分40秒、制御負荷感度試験90秒（これらの合計8分12秒。起動・Smoke等の前段時間は含まない）。Batteryは残量79%から76%、節電OFF。両条件とも`Reversi Measurement`プラン、Windows自動スケジューリング、Normal優先度、全18論理プロセッサのaffinityで実行した。プロセス単位のWindows標準sleep holdを使用し、解除を含む終了経路を備えた。電源状態変化、20%以下停止、standbyはなかった。P3 Smokeは最初の失敗・修正後成功を両方保存した。標本順は登録seed `2026121319` による層内混合、P0/P1各5 warmup後に採取した。
- raw・checkpoint・Smoke・プロセス/電源snapshot・MT診断trace、実行時source/config・凍結F・登録を含む64ファイル（tar内manifestを除く）は[原証拠tar.gz](evidence/20261214_environment_calibration_raw.tar.gz)に保存し、各ファイルとarchiveのhashは[inventory](evidence/20261214_environment_calibration_raw_inventory.json)に記録した。archive SHA-256: `263014f3140e448a5d87828b860105e545b8d60775034258f742f11bcde803b8`。計測時コードSHA-256は`6446f26d72190060702579f2351190172060091356c0eeeed68671e119c37846`、計測後のstrict型検査対応コードは`d48aa0db1f265f187d27eee1c72f8f07dfc34b9c75a54f038f1a5526ae1db034`。後者は実験後にimportと型絞り込みを明示した変更で、計測時の正確なsource bytesはarchiveの`executed_source/`に保全した。実行時テストSHA-256は`820205261c0c95995dec7a3047cfe1a51a1cae10f944d9f18c9f820934793ca1`。Full証拠は[Full quality tar.gz](evidence/20261214_full_quality_evidence.tar.gz)、[inventory](evidence/20261214_full_quality_evidence_inventory.json)に保存した。archive SHA-256: `ce6d19ae773cd61a2af5aae357c8df01419cc1fc5ab3f58abf692450b93eded7`、inventory SHA-256: `f16ccfc1c23a93756bb61678eef5b15f7e40b7be6323226a66fa6a110eb85fc5`。

## P0/P1 CPU Probe

既存P0は、90,000整数演算を5回行い各回を`perf_counter_ns`で測る。1回のprobe値は5標本の中央値。A2ではこのprobeをペア前後に1回ずつ実行し、両中央値の対称比 `max/min` をCPU比とする。1.20超過は同じAC/Battery・節電層内でのCPU Probe所要時間差が20%を超えたことを示す。これはAIの探索速度が20%変わったことや、原因がCPUクロック低下だったことを直接証明しない。

| 条件・計測 | 中央値 | p95 | 最小–最大 | 標準偏差 | CV | 同条件中央値比>1.20 |
|---|---:|---:|---:|---:|---:|---:|
| AC P0 | 8.097 ms | 9.186 ms | 7.587–9.186 ms | 0.412 ms | 5.0% | 0/20 (0%) |
| Battery P0 | 9.353 ms | 11.378 ms | 7.431–11.378 ms | 1.040 ms | 11.1% | 2/20 (10%) |
| AC P1・200万演算 | 188.745 ms | 215.705 ms | 173.728–215.705 ms | 11.949 ms | 6.3% | 0/20 (0%) |
| Battery P1・200万演算 | 223.188 ms | 276.587 ms | 202.576–276.587 ms | 17.069 ms | 7.6% | 1/20 (5%) |

同じ節電OFF・プランでのBattery/AC中央値比は、P0 1.155、P1 1.183。測定時刻が連続せず、試行数も各1回なので、電池駆動そのものの因果効果や長期性能差の分布までは推定しない。P1のプロセスCPU時間/壁時間比中央値はAC 0.975、Battery 0.861。P2の各標本`process_cpu_ns/wall_ns`比の平均はACでF 0.963・MT 1.074、BatteryでF 0.809・MT 0.954。P3の各標本`child_process_cpu_s/genmove_external_s`比の平均はACでF 0.975・MT 0.962、BatteryでF 0.873・MT 0.859だった。P2は短い探索の比率で0や1超の値も混在するため記述値に留め、clock粒度・並行実行等の原因を断定しない。Batteryで壁時間に対する待ち・割込みが増えた可能性はあるが、単一stageから原因は分離できない。

Environment Reliabilityで報告したCV 0.20–0.64は、短いprobeを20回反復した設定別分布の大きさを示すが、時間順の自己相関や区間別の持続的な性能低下を示す指標ではない。今回の通常負荷下では、各回5サブサンプルの中央値を使ったP0のCVはAC 5.0%、Battery 11.1%、P1は6.3%、7.6%だった。一方、AC制御負荷中はP0 CV 25.1%、P1 9.3%で、20回中7回ずつがアイドル群中央値比1.20を超えたものの、負荷中の中央値比はP0 1.096、P1 1.176に留まった。したがって旧CVはprobeの短期分散・バックグラウンド干渉に敏感だったこととは整合するが、純粋な計測noiseとも持続的な性能低下とも断定できない。今回も長時間の時系列・複数日反復はなく、持続性を識別する設計ではない。

## P2固定深度とP3実探索

P2は同一盤面・手番・W0・bitboard・static ordering・深度4・TTなしで、F/MTを別プロセス実行した。4局面すべてで反復結果が安定し、F/MTの着手・値・深度・nodes・leavesが一致した。12標本全体の中央値はP2 FがAC 57.2ms、Battery 66.6ms、MTがAC 32.1ms、Battery 44.7ms。局面ごとのBattery/AC時間比はFで1.088–1.201、MTで1.197–1.269。従ってこの試験条件では電池時の固定深度探索は遅かったが、4局面・各3反復の短い開発診断に限る。

P3は各候補・局面4回の別プロセスgenmove。Fは内部探索診断不能。MTは全標本で正常な応答を返し、7秒目標超過は0/64、プロトコル不正0。外部genmove時間はFがAC中央値1.115秒（範囲0.560–3.507秒）、Battery 1.370秒（0.627–4.528秒）。MTはAC中央値6.176秒（6.176秒付近でほぼ一定）、Battery 5.929秒（5.333–6.193秒）。MTの完了深度はACが6/7/8深度で4/8/4標本、Batteryでも4/8/4標本だった。MTのP3探索nodes中央値はAC 324,904、Battery 242,539、探索NPS中央値はそれぞれ約52.6k、42.3k。Batteryでは時間上限までに処理できるnodesが少なかった。

MTは固定時間を使う探索方式なので、応答時間がほぼ一定なのは実装の期限管理による。P3の時間が性能順位を示さないことを示す実測であり、P2固定深度時間との順位相関も事前登録の合格値ρ≥0.70に対しAC -0.452、Battery -0.119だった。各8点の小標本・順位タイでもある。P0/P1は局面別探索順位を作らず、P2/P3順位条件は不合格。プローブ単独による資格判定は採用せず、外部応答時間、MTの完了深度/nodes、CPU Probe、OS負荷を分けて読む。

## 負荷感度・PC環境

ACのみ2個の管理下CPU負荷workerを90秒実行した。起動したPIDだけを`finally`で終了・待機し、残留processはなかった。Windowsの強制終了を示す終了コード1で、自然終了ではない。system CPU busy fractionは0.159。アイドルP0中央値に対する負荷時中央値は1.096、P1は1.176で、どちらも登録した1.20感度水準を中央値では超えなかった。一方、アイドル中央値に対し1.20を超える標本はP0 7/20、P1 7/20 (35%)、負荷時CVはP0 25.1%、P1 9.3%。短いCPU負荷にはtailが反応するが、1.20の中央値感度基準は満たさない。BatteryのP0同条件内超過率10%は登録上限5%を超えた。ゆえに、登録した総合プローブ選定条件は満たしていない。

PCはIntel Core Ultra 5 125H、14物理コア・18論理プロセッサ。Windows CPU Set APIはEfficiencyClass 1の高速側4物理コア相当とClass 0の効率側10物理コア相当を示す。E-coreとLP E-coreの区別は得られない。番号順からコア種別を割り当てていない。実行プロセスはaffinity mask `0x3ffff`、priority `Normal (0x20)`。Windows power modeはBalanced、active planは`Reversi Measurement`。P-core限定、特定P-core、E-core限定比較は現行API情報だけで安全に指定できないため本校正では実施していない。Environment Reliabilityで既に行ったAffinity/Above Normal/High/Balancedの比較でも、1.20超過を再現性よく減らす設定は確認されず、固定Affinity、Above Normal、High、Balancedは採用しない。

CPU温度、実クロック、thermal/power limit throttling、実消費電力、Intel Thread Director内部選択、条件別電池持続時間は取得不能。process snapshotは一部のBrave/Code等のCPU時間差を記録したが、全processに対する権限はなく、瞬間負荷との因果対応はできない。A2の超過した三ペアも全てAC・節電OFFで、ペア内電源変化・standbyなし。A2の前後CPU中央値はペア04 7.75→15.08ms（ratio 1.945）、05 7.44→9.01ms（1.211）、08 7.60→11.51ms（1.515）。当該rawのプロセスCPU情報は欠測で、OS loadは12.2–16.9%だが安定ペアとも重複する。従って、バックグラウンド処理、熱、電力制御のどれがA2を引き起こしたかは特定不能である。

## 評価契約とCandidate-B提案

Candidate-A2の登録は、各ペアの前後P0対称比≤1.20を当該実験の環境条件に定めていた。12ペア中3ペアが超過し、A2はその事前登録条件により独立評価へ進まなかった。この判定・成績を遡及変更せず、適格14局だけの成績を資格判定へ合算しない。

一方、`docs/harness_contracts.md` §8の正式単独評価要件はconfirmatory/source schema 5、全予定局の母集団・抽出・coverage・referee・棋譜/プロトコル・budget/測定/sourceの必須verifiedをANDで要求する。確認した契約本文には、別の新規confirmatory実験を開始する前提としてCandidate-A/A2の進出合格を必須とする一般条項は見当たらない。従ってMTのCandidate-B独立登録は、A2からの自動進出ではなく、新規の独立confirmatory候補として契約上提案できる。A2の結果は開発参考のみで、正式資格を与えない。F/MTのsource/config/zip hash、未使用50ペア、評価source/予算、環境基準、失敗・再試行上限を新規に事前固定し、正式ANDの検証に通す必要がある。

今回の測定は短期条件であり、Candidate-Bの環境閾値を採択する根拠としては不足する。次の登録案ではA2の1.20を遡及変更せず、P0を環境異常警報として残し、資格条件は同一ペア内の電源・standby・CPU条件の観測と、両候補の直接genmove時間/MT探索深度・nodesの前後比較を事前登録する。閾値の具体値と候補条件は登録前に確定し、結果を見て調整しない。今回のP3 wall-timeを単純な速度基準として使わない。

Formal contract自体のschema、AND資格、confirmatory要件は変更不要。Candidate-A2個別のP0 1.20条件は維持された過去の条件であり、新規Bに共通適用される契約本文の閾値ではない。新規登録で異なる環境測定条件を採る場合は、その差を登録案に明記し、必要な承認・品質検査を通してから開始する。

1.20は、本校正の定義では同じ条件群の代表値に対するprobe時間の20%超過頻度を数えた記述量であり、AI探索速度の20%低下や環境原因を意味しない。Candidate-A2ではペア前後probe中央値の対称比として事前登録された実験固有の除外条件であり、その資格判定には引き続き適用する。新規評価では、①固定深度の棋力・探索再現性を同一局面の着手/値/nodes/depthと探索時間で、②時間制約下の実用性を候補自身のend-to-end genmove時間・完了深度/nodes・timeout/protocol安全性で、③環境適格性を電源/standby/残量/監視欠落等の客観記録と事前に固定した同条件probeの前後観測で、それぞれ別々に扱うべきである。今回の標本は基準値を再設計するには短く、B向けの数値閾値はここから採択しない。新登録で閾値を定めるなら、先にprobeとgenmoveの関係・誤警報率を十分な独立区間で検証し、勝敗に触れる前に登録する。AI faultや7秒超過を環境除外へ移さない。

## 再試行機構と検証

制御環境異常を注入した既存runner回帰16件が成功した。確定済み環境不適格pairは上限1回だけ再試行され、初回原証拠を保持し、環境不適格attemptを採点対象に選ばず、最終適格attemptだけを解決結果へ選ぶ。AI fault/7秒超過は環境理由で再試行されず、invalid pairはadvance eligibilityを失う。前段でEnvironment Reliabilityの不完全attempt checkpoint中断・再開Smokeも完了済みである。今回、自然発生した長時間環境異常からの実機再試行は行っていない。

校正対象の専用テスト6件とCandidate-A runner関連16件、制御異常再試行を含むテストは成功した。最初のFull `quality-0b2c5a5fba814378a5ca6cc915bbd1cf` は、新規moduleのstrict mypy scope未登録によりtyping_scopeが失敗し、pytest 2,241件中16失敗・16 errorとなった。新規moduleを`pyproject.toml`のstrict型検査対象へ登録し、scope/runner回帰を含む8件と全56 strict mypy対象を再検証した。2回目のFull `quality-096115cd8dbe42aaab716559f7637e10` は11工程すべて成功、pytest 2,241 passed・0 failed・0 error・0 skipped（714.129秒）、独立smokeも成功（7.984秒）、終了値0だった。初回失敗と成功runの原証拠を[Full quality tar.gz](evidence/20261214_full_quality_evidence.tar.gz)へ保存した。品質ゲートはソース品質を確認するものであり、Candidate-Bの正式評価資格を付与しない。

## 残る限界

各電源条件の校正は1stageのみで、長時間の熱平衡、時刻を跨ぐ変動、反復日間差は未測定。P3は4局面、候補ごと16標本で候補別相関には不足し、Fの内部探索診断は取得不能。thermal/clock/power telemetry、全processへの権限、P-core/E-core/LP E-coreの完全なCPU Setラベル付けも未確認。これらを推測で補わない。

## Candidate-B登録提案とGit状態

正式契約本文には、A/A2の開発ゲート合格をすべての新規confirmatory登録の共通前提とする条項を確認できなかった。このためMTを新規Candidate-Bとして独立登録する案は契約上提案可能だが、自動進出・合格・本番開始許可ではない。具体案は[Candidate-B独立登録提案](20261214_candidate_b_independent_registration_proposal.md)に記録した。A2個別の不通過判定は維持し、A2結果や今回の校正結果を新規正式対局結果へ合算しない。

Candidate-Bの100局は開始していない。校正成果と原証拠はmainへ統合済みであり、この完了監査で追加した統計・解釈もmainへ反映する。

独立した環境校正をさらに長引かせる根拠は得られなかった。次はMTを自動昇格させず、新規source/hash・未使用50ペア・環境適格条件・再試行上限を先に固定するCandidate-B confirmatory登録案の審査へ進めるのが妥当である。別途、候補採否を先取りせずにSearch Quality/Ordering研究を進めることも可能で、今回の結論はそれらの実装・評価を代行しない。
