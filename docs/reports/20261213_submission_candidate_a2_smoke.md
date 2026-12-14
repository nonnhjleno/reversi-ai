# Submission Candidate-A2 Smoke結果

事前登録した本番集合とは別の序盤1件で、MT対Fを先後交換して2局実行した。実験IDは `20261213-01`。これは起動・対局・証拠収集の確認であり、本番24局の勝ち点率や進出条件には合算しない。

| 項目 | 結果 |
| --- | ---: |
| 成績 | MT 2勝0敗、勝ち点率100%、平均石差+29 |
| 黒／白 | 各1勝 |
| 対局時間 | 269.7秒 |
| 最大genmove | MT 6.177秒、F 4.307秒 |
| 7秒目標超過・プロトコル違反 | 0件 |
| CPU比・層 | 1.035、AC・節約モードOFF |
| OS全体CPU負荷 | 13.7% |
| 環境異常・再試行 | なし |

独立審判の原記録は両局正常終局し、保存結果と着手・盤面・得点を再検証した。Fの内部探索診断は取得不能。Smokeだけでは進出判定を行わず、解析のdecisionは `pending` である。

登録、全局対局原証拠、MTの探索trace、環境記録、再解析結果を含む28ファイル・2,548,550 bytesを [Smoke原証拠アーカイブ](20261213_submission_candidate_a2/submission_candidate_a2_smoke.tar.gz) に保存した。アーカイブSHA-256は `0880956d064323667bae35e40fb27c6d40babc58f4520b78d5f5b7cbc3e671c8`。[inventory](20261213_submission_candidate_a2/submission_candidate_a2_smoke_inventory.json) は各ファイルのサイズとSHA-256を記録する。

同じ先後交換ペアの電源層は `ac:saver_off` で一致し、CPU比は1.20以下、7秒超過・違反・停止・再試行はなかった。本番24局に進むためのSmoke条件を満たした。本番開始前に取得したPC電源状態はAC、バッテリー78%、節約モードOFFだった。
