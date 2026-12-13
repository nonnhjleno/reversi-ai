# Environment Reliability 調査・改善報告

## 判定

長時間評価を始める準備として、完了済みの環境不適格attemptを勝敗と切り離して記録し、事前登録した上限内で同じペアを再取得できるようにした。CPU・OS・電源設定を調査し、Windows CPU Set、プロセス優先度、電源プラン、AC・バッテリーを短時間比較したが、CPU比1.20超過を再現性よく減らす設定は確認できなかった。固定Affinity、Above Normal、High、Balancedへの変更は採用せず、実験専用の永続設定も導入していない。

Submission Candidate-A/A2の成績、資格、判定、原証拠、Fの凍結ZIP、MTの評価関数・W0・探索設定は変更していない。今回、Candidate-A3、Candidate-B、独立100局の棋力評価は実施していない。

## A2の環境異常

Candidate-A2のCPU比超過はペア04が1.945、05が1.211、08が1.515だった。全12ペアがAC接続、節電モードOFFで、ペア中の電源変化とstandbyは記録されていない。ペア04・05・08の区間前後のCPU中央値はそれぞれ7.75→15.08ms、7.44→9.01ms、7.60→11.51msだった。

A2にはプロセス別CPU時間、実クロック、CPU温度、thermal/power limit throttlingの記録がない。したがって、電源状態やstandbyは当該超過の直接原因ではなく、背景処理・熱・電力制御のどれが原因かは特定できない。A2で確認できるOS全体CPU負荷は、超過ペアで12.2〜16.9%だったが、安定ペアの値と重なる。これだけでは原因を分離できない。また、対局後に確定した完了attemptのCPU blockerが再試行条件に接続されていなかったため、登録上限1回の再試行は起きなかった。この不一致を今回修正した。

## PC・OS・電源の確認

| 項目 | 観測結果 |
| --- | --- |
| CPU | Intel Core Ultra 5 125H、14コア・18論理プロセッサ。Intelの仕様はP-core 4、E-core 8、LP E-core 2、Thread Director対応。 |
| Windows CPU Set | 18件。EfficiencyClass 1が高速側4物理コア相当、Class 0が効率側10物理コア相当。OS API結果からE-coreとLP E-coreを分離できなかった。番号順でコア種別を推定していない。 |
| Windows 11電源モード | Win32のユーザー設定値はAC・DCともBalanced。バッテリー節電はOFF。 |
| 現行 `Reversi Measurement` プラン | CPU最小状態はAC 100%・DC 5%、最大状態は両方100%。最小アンパークコア数15%・11%、boost mode index 2、EPP index 33・50。 |
| Windows `Balanced` プラン | CPU最小状態はAC・DCとも5%、最大状態は両方100%。コアパーキング・boost・EPPの観測indexは現行プランと同じ。 |
| Python診断プロセス | 初期優先度Normal、EcoQoSのexecution-speed制御なし。Affinity・優先度試験の終了時にCPU Setと優先度が復元された。 |
| CPU温度・実クロック・throttling | CPU package温度、実クロックMHz、thermal/power limit throttlingは取得できなかった。ACPI温度zoneはWMIから取得できず、`% Processor Performance`は相対カウンターのためMHzとして扱わない。 |

CPU SetのEfficiencyClassはWindowsが返す属性を使用した。Microsoftの説明では、数値が高いCPU Setほど高速だが電力効率が低い。CPU SetsはOSの電力管理と併用できるaffinity APIである。P-coreの同定はIntel仕様とOS属性グループ数の対応に基づき、個別LP番号の並びから推測していない。

測定中のOS全体CPU負荷は概ね13〜18%だった。記録したプロセスCPU時間では `logioptionsplus_agent.exe` が各条件で約3.0〜4.8 CPU秒と、繰り返し上位に現れた。`Code.exe`、`brave.exe` などの活動も記録された。ただし集計は4ブロック全体であり、個別probeの遅延と同時刻に対応付けていない。Logitechプロセスを含む背景処理が超過を引き起こしたとは結論できず、サービスや利用者アプリは停止していない。

## 短時間比較

実験IDは `20261213-02`。CPU probeは既存の90,000回整数処理を20回、各probe内部5標本で測定した。条件順は再現可能なseedで4ブロック内を並べ替えた。CPU比は各runの5標本中央値を、そのブロックの自動スケジューリング5 run中央値と対称比 `max(a,b)/min(a,b)` で比較した。1.20超過の分母は20 runである。この値はCandidate-A2ランナーのペア前後中央値比と同じ推定量ではなく、設定比較用の診断指標である。

| 電源条件 | 自動・Normal | P-core相当Affinity | 単一P-core相当Set | Above Normal | High |
| --- | ---: | ---: | ---: | ---: | ---: |
| AC・Reversi Measurement | 9/20 | 12/20 | 15/20 | 14/20 | 15/20 |
| AC・Balanced | 8/20 | 16/20 | 16/20 | 13/20 | 13/20 |
| バッテリー・Reversi Measurement | 4/20 | 8/20 | 11/20 | 8/20 | 10/20 |

各条件のCVは0.20〜0.64で、probeのp95は概ね14〜75ms、最大値は56〜230msだった。E-core/LP E-coreを含む低EfficiencyClassではAC・バッテリーとも中央値比が高く、単一高速CPU Setも安定性を改善しなかった。High優先度はOS・referee・監視処理への影響をこの診断だけでは評価できず、CPU比も改善しないため採用しない。Above Normalの結果も条件・電源ごとに一貫せず、採用根拠にならない。

ACの現行プランとBalancedのCPU probeは測定順が現行→Balancedで、各プラン1実行のみのため、条件間の速度差を因果効果と解釈しない。現行プランで自動・Normalの中央値は21.58ms、Balancedは50.48msだった一方、CVはそれぞれ0.496・0.468であり、1.20超過頻度も同程度だった。追加の熱定常測定・電力計測は実施できていないので、長時間運転での温度上昇・throttling・電池寿命は未確認である。

バッテリー比較は利用者の許可後に現行プランで実施した。開始・終了時とも残量75%、バッテリー駆動、節電OFFだった。AC接続には戻さず、電源プランやOS電源設定は変更していない。CPU probeの自動・Normalは中央値9.94ms、p95 19.47ms、CV 0.336、1.20超過4/20だったが、AC試行と連続ブロック・個別runで対照化したものではない。ACとバッテリーの優劣は判定しない。

### F・MT固定深度診断

凍結FとMTを同じPythonプロセス、同じCPU affinity・優先度条件に置き、初期盤面、Manual Mobility評価、bitboard、static ordering、深度4で各条件12組ずつ比較した。各組のF/MT順は交互にした。全条件・全組で着手 `[3,2]`、評価値 `-0.0064`、nodes 225、完了深度4が一致した。NPSと探索時間は記録したが、単一局面の測定で、対局性能や候補の棋力を示さない。FのZIPとMTのソースは読み取り専用で使用した。

## 実装・安全性

- attemptの完了封印と環境適格性・採点資格・再試行・ペア最終確定を分離し、`pair_resolution.json` をattempt外に追加した。追補監査では、環境blockerのあるattemptを最終選択できる分岐を修正し、選択履歴と封印済み環境factsの両方を検証する。
- CPU比1.20超過、ペア中の記録済みstandby、新旧が判明した電源状態変化だけを客観的な環境再取得理由にする。AI faultまたは7秒超過を含むattemptは環境理由で再試行しない。ペアあたり1回を超えず、最初の適格attemptを選び、全attemptのSHAを記録する。
- 環境snapshotにプロセス名、PID、累積CPU秒、優先度を追加した。コマンドラインは取得しない。権限等で読めないプロセスは取得不能として記録する。
- 既存のWindowsプロセス単位スリープ抑止と `finally` 解除経路は維持した。恒久電源設定、セキュリティ機能、サービス、利用者アプリを変更・停止していない。明示的スリープを禁止していない。
- 修正対象の `tests/test_submission_candidate_a.py` は16件PASS（直接CPython 3.13.5）。先行Full品質ゲート（11工程、pytest 2,233件、独立smoke 1件）はcommit `973e34c`時点の結果で、追補修正commit `6bd1a41`を含まない。
- 追補後の実runner Smokeは登録済みMT対Fの先後2局で開始し、バッテリー22%から20%・節電ONになった時点で199.28秒後に `battery_at_or_below_threshold` 安全停止した。leg 0は終了観測まで進み、leg 1が途中中断した。
- 電源回復後、同じpairを登録済み上限内で1回だけ再開し、終了値0で完了した。合計2 attempt・再試行1回、初回停止reasonを保持し、再attempt `bb8bbc515bec` だけが `eligible_final` に選択された。protocol fault 0、7秒超過0、環境blockerなし。pair resolutionと完了markerを再検証した。Smokeは候補進出資格を持たず、棋力判定にも使っていない。
- 中断attempt・stop記録は[部分Smoke原証拠](20261213_runner_smoke_evidence.tar.gz)と[inventory](20261213_runner_smoke_evidence_inventory.json)に、再開後の2 attempt・pair resolution・分析JSON・登録入力資産は[完了Smoke原証拠](20261213_runner_smoke_resumed_evidence.tar.gz)と[inventory](20261213_runner_smoke_resumed_evidence_inventory.json)に保存した。
- 追補後のFull品質ゲート `quality-3efbd0a3b469413da8b4ca41545e5486` は11工程すべてPASS。pytestは2,235成功・0失敗・0 error・0 skip（576.99秒）、独立smokeは1成功。実行前後のsource hashは一致した。quality.jsonは `evaluation_results/quality-3efbd0a3b469413da8b4ca41545e5486/quality.json`、SHA-256 `27c738c973fc774009338d4099fba5c90af74ca34ee5aa491c6a9144f3efdbfa`。

## Candidate-Bと次段階

Candidate-A2は24局の記述比較であり、CPU比超過が3/12ペアあったため、Candidate-Bの現行候補としては不適格である。`docs/harness_contracts.md` の正式単独評価はconfirmatory/source schema 5と全予定局の母集団・抽出・対局・予算・測定・source検査を要求する。A2の結果から50ペア・100局へ進まず、A1の判定も変更しない。

独立評価の条件案は別紙 [Candidate-B事前登録案（未登録）](20261213_candidate_b_preregistration_draft.md) に置いた。実行登録として有効化するには、新しいGoalで環境適格な候補の固定・資格確認と、未使用held-out母集団の監査を先に完了させる必要がある。今回の作業でCandidate-A3やBの対局を始めない。

## 証拠・再現性

測定証拠一式は [圧縮アーカイブ](environment_reliability_evidence.tar.gz)、メンバーSHA・サイズ・位置付けは [inventory](environment_reliability_evidence_inventory.json) に保存した。`*-final.json` のSHA-256は次のとおり。

| 証拠 | SHA-256 |
| --- | --- |
| AC・Reversi Measurement | `48b0d846fb8c203cb9bf09817ec51d3e56a06cf40658a022dd12e18ea403fc90` |
| AC・Balanced | `f3058f8b4d4c85a69a1508d3fd8f2a7d1b317bff50d078e02acf55c6bee6bc87` |
| Battery・Reversi Measurement | `8fb71bb3c352e5fdd8d97929eb41c08a652baf963153e2156104edf3ecf71a42` |
| PC環境snapshot | `359cda5007083184cc8bf3372e0543dd9a39330f8548c8d222975a9b465c4916` |

結果を見て無効pilotや予備集計を削除せず、全てアーカイブに含めた。アーカイブSHA-256は `3632044adbb835c10aef5fa4c73ff5b18c14e52d13d2bb9021dd1041faf530d4`、inventory SHA-256は `22d66fe1bf46a5c20385827020f69c24f4900b1e3412f37c1d8c4be085a99bda`、事前登録SHA-256は `28024654654685205e3f3e3909efedb23281a6f0d71c936d6a7f34140d887699`。再利用用の測定スクリプト [environment_reliability_measure.py](../../../tools/environment_reliability_measure.py) の現行SHA-256は `ee4ff54cb0cc31129f9dd17dd76546e59ac03a624fa57adbb8e94752410c2a18`。final測定後に同じ測定条件・集計式を保ったまま、残量20%以下・電源状態変化の安全停止とstrict typing対応を加えてtoolsへ移動したため、このSHAは当時の実行bytesのhashではない。各raw JSONは測定スクリプトSHAを内包しておらず、測定時スクリプトbytesも別保存していない。FのZIP SHA-256は `5f7ab8381d5782149bb2a38e94c10043cc8f7336f00f134c46813b8ca4146196`。MTの読み取り対象ファイルSHAは、final JSONの `search_inputs` に保存した。

## 未確認事項

実CPUクロック・package温度・throttling、CPU電力、AC/Batteryの熱定常差、正常終局後の環境不適格attemptを使う実機再試行は未確認である。今回の実機Smokeでは、安全停止した不完全attemptからの再開を確認した。commit `973e34c`は初回レビュー用実装。追補実装`6bd1a41`、部分証拠保全`6ad812a`、Smoke再開証拠`5af146d`をレビュー用ブランチに記録した。mainへの統合は未実施。測定時スクリプトの完全なsource hashは保存されていない。短時間の数値から環境安定性の改善を断定しない。
