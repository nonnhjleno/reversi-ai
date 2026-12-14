# Submission Candidate-B 最終監査とManual MT採用

## 判定

Candidate-B（実験ID `20261214-02`）は、事前登録された時間制限付きconfirmatory評価の必須資格と採用条件を満たした。Manual MTを正式採用し、後続研究の凍結基準を `manual_mt_v1` とする。今回の評価は同一外部時間制限における実用棋力比較であり、同一ノード数または同一CPU時間での比較ではない。Candidate-A/A2の資格・判定は変更せず、結果も合算していない。

## 原証拠の再検証

登録と実行記録は50件の選択序盤ペアを指定し、独立referee、先後交換、直列実行、CPython 3.13.5、候補ハッシュ、乱数seed、起動5秒・通常応答1秒・genmove外部期限10秒・目標7秒・MT内部上限6.5秒、環境・再試行規則を固定していた。凍結F ZIPのSHA-256は `5f7ab8381d5782149bb2a38e94c10043cc8f7336f00f134c46813b8ca4146196`、entrypointは `63a8355f0b9f779d62d6544eeca094324e4e33d545c113498cedb81cab76eb45`。実行登録JSONのSHA-256は `299dbe2bc964a78ce19376fb25d48b292208a7c64db94842925dcd07c10467b3`、事前登録設定は `benchmark_sets/submission_candidate_b/20261214-02.json`。

通常の `verify` は50ペアの検査後、診断行に `case_id` がなく `KeyError` で終了した。`_verify_attempt` の返す行へ、同じ検証済みjobにある登録済み序盤IDを追加する読み取り専用アダプターを使って同じ検査を完了した。採点対象・資格判定・原証拠は変更していない。標準 `analysis.json` のSHA-256は処理前後とも `1f9a39825bb1100cb265a6492e1b7814c93b832c87aba3688a4dc8f7600f318f` で、再構築した統計と診断は保存済み値に完全一致した。補完したIDは診断欄だけに反映した。検証JSONのSHA-256は `0e21293ebeb3893f3eb20e967bd499b3d2dcab3da98bf7e490828ba1924481e2`。

全50/50ペア・100/100局をfresh検査した。各ペアは初回attemptが適格で再試行は0。全8資格軸（母集団、抽出、coverage、対局、予算、時間、測定、source整合）はverified、100局のschema 5 source report、棋譜、通信、時間予算もverifiedだった。安全性違反・環境失格は0件。実行時の電源状態は全50ペアでAC・saver off。CPU比1.20超過は30/50ペアで、登録どおり診断指標に留め、除外・停止・再試行には使っていない。Candidate-A/A2の判定は変更していない。

保存JSONの `statistics.formal_eligibility=not_assessed` は、統計APIが算術計算自体へ正式資格を割り当てないという意味である。研究全体の資格はsource inspectionと8軸AND判定で評価され、fresh再検証では全軸verifiedだった。`qualified_for_independent_evaluation` は旧CLIのqualificationラベルで、別の独立評価へ進む許可や採用保留を意味しない。Candidate-B自体が独立confirmatory評価であり、採用決定は本レビューで確定した。

## 成績と採用条件

| 条件 | 結果 | 判定 |
|---|---:|---|
| coverage | 50ペア・100局、全件検証 | 合格 |
| MT勝敗 | 72勝25敗3分 | 合格 |
| 勝ち点率 | 73.50%（95% paired bootstrap CI 66.00–81.00%） | 55%以上、下限50%超 |
| 平均石差 | +16.21石（95% CI +12.27〜+20.21） | 正、下限0超 |
| 黒番 | 36勝14敗 | 記録済み |
| 白番 | 36勝11敗3分 | 記録済み |
| 7秒目標超過 | MT 0、F 0 | 合格 |
| プロトコル・安全性 | 100局検証済み、環境失格0 | 合格 |

区間は登録seed `202612140833`、20,000回、序盤ペア単位の `paired_bootstrap_percentile_v1` による。時間優先探索では実行ごとの着手・到達深度の完全一致を要求せず、登録済み手続き・source・原証拠から同じ集計と判定を再構築できることを確認した。

## 採用構成と凍結基準

`manual_mt_v1` は高速化済みBitboard、Manual固定W0 `(100, 32, 5, -6, 25, -35, -12, 0)`、Alpha-Beta、時間優先型反復深化、Static Move Ordering、TT無効、MT内部上限6.5秒・応答目標7秒を保持する。Candidate-BのCPython条件はWindows CPython 3.13.5 AMD64。全ファイルSHA-256は `baselines/manual_mt_v1/manifest.json` に固定した。FのZIP、従来のF/F′/MT識別子、Candidate-B用held-out序盤を変更・再利用しない。

後続研究は、提出版更新と互換性確認、Search Quality-A、Ordering、高速探索、Alpha-Beta、Manual-D/E、Ridge、GBDT、NN、自己対戦方策・教師信号、MCTS、Opponent Modeling、Hybridの順とする。Search Quality-Aでは浅い探索で低順位だが深い探索で有力となる着手、最善手発見率、Regretを評価する。今回ここから先の実装・対局は行っていない。

## 保存先と制約

原証拠・環境ログ・登録・保存済み集計は `evaluation_results/submission-b/20261214-02/campaign/`。再構築した監査結果は `campaign/final-review/reconstructed-verification.json`。正式採用報告は本ファイル、研究基準の凍結資産は `baselines/manual_mt_v1/`。このレビュー段階では提出ZIP・提出サーバ反映を行わず、提出用互換性ブランチで別途検証する。
