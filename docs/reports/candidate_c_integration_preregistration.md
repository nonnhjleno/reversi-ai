# Candidate-C 統合・事前登録の完了記録

更新日: 2026-12-17。対象実験: `20261217-01`。正式候補: `adap-d3-ekh-m1`。

## 1. 完了した範囲

- `research/candidate-c-preparation` の3コミットを `main` へ fast-forward 統合した（`3e4a6c6` → `4bf9f02`）。
- 独立序盤を決定的に生成・監査する `tools/submission_candidate_c_setup.py` を追加した（`4dfea03`、参照path修正 `c701f0c`）。対局・探索は実行していない。
- 正式候補 `adap-d3-ekh-m1` と凍結比較対象 `frozen-submission-phase10b` を固定した設定 [`20261217-01.json`](../../benchmark_sets/submission_candidate_c/20261217-01.json) を作成し、事前登録した（`e00cf2c`、品質証拠参照更新 `164faa3`）。
- 独立序盤母集合・監査・選択manifestを許可済み研究資産root（`evaluation_results/submission-c/20261217-01/`）へ保存し、`plan` と `register` を成功させた。本番対局は起動していない。
- mainの実バイトに対する Quality Full と Candidate-C用 Research Full が成功した。
- 事前登録状態の `plan` を再実行し、`ready=true`（候補A source hash・凍結ZIP・Research Full証拠・序盤選択・seed再利用）を確認した。
- `main` を `origin/main` へ push し（`3e4a6c6..a604c0e`）、同一commitのGitHub Actions `Quality`（run 143）が `success` で完了した。

## 2. 固定した比較条件

| 項目 | 固定内容 |
|---|---|
| 候補A | `adap-d3-ekh-m1`（`reversi_player`、entrypoint `reversi.py`、環境 `REVERSI_MOVE_ORDERING=adap-d3-ekh-m1`、`bitboard`、`manual-mobility`、`time`） |
| 候補A探索 | 時間予算、内部上限6.5秒、応答目標7秒、起動期限5秒、通常コマンド期限1秒、genmove外部期限10秒 |
| 比較対象B | `frozen-submission-phase10b`、凍結ZIP `sb/submissions/phase10b/ranger-phase10b-fixed-bb-d6-20261201-bf84ab2.zip`、SHA-256 `5f7ab8381d5782149bb2a38e94c10043cc8f7336f00f134c46813b8ca4146196`、予算は既登録6.5秒探索を維持する`none`免除 |
| 対局設計 | 50ペア・100局、同一開局で先後交換、1ワーカー直列、placements 12 |
| 統計 | bootstrap 20,000回、信頼水準0.95、合格条件は勝点率55%以上・95%区間下限0.5超・平均石差正・石差区間下限0超・全8軸verified・安全性違反0 |
| 予算設定hash | A `2256ffd117dfd272767b2a5f2a8badce61eac876adbb8ca98df2984e1ab08f39`、B `3b43ad1d7df1691f028795ed12a589c7c9b9135ea3dcea969f5cb23e4d414216` |
| launcher SHA-256 | `c6b16e45cadaa59fc0313db2172d31dbdfd5e5079ea03ef99c77fbaeb2746d0b` |

候補Aの実バイトhash（登録対象27ファイル）と凍結ZIP member hashは設定に記録し、`plan` で実bytesと照合した。候補選択はOrdering-2/3の第一候補という引き継ぎ条件によるもので、正式採用や優位性の証明ではない。

## 3. 独立開局・seedの確定

| 項目 | 値 |
|---|---|
| 実験ID | `20261217-01` |
| generation seed | 202612170701 |
| selection seed | 202612170711 |
| match seed | 202612170721 |
| bootstrap seed | 202612170731 |
| 生成本数 | 512（12着手、held-out、D4対称重複排除） |
| 除外後母集団 | 502件、`population_hash` `84e30da188501724faefc64f28a1eafafb5da5676e1a1798051f2ee502d9ef57` |
| 母集団ファイルSHA-256 | `9596cea47f2d926bcce3121b1e104397aad2c36b7361a38664aca5dfa4b94373` |
| 監査ファイルSHA-256 | `0c7df8509851ee356031e07d7725633b959b216e716ec77fa460428e2185d184` |
| 選択 | 50件、selection_hash `b7b2dec962e5e9d0cfc4ca3bf5f8999f981600effe7256ba3e7a91cf71da3f30` |
| 重複 | 選択50件と既使用case 0件、既使用D4 orbit 0件 |

重複監査は、A2監査の履歴417原本、Candidate-A1/A2・Candidate-B・Ordering-3・Search Qualityの既登録資産、Phase 7 102,400局の12配置D4 orbit 101,757件、Phase 11 teacher 25,514,097行を照合した。生成512件のうち、Phase 7との重複3件とteacherとの重複8件を含む10件を除外し、履歴case/orbitとの重複は生成件・選択件とも0件だった。未使用の独立序盤は事前探索・強さ評価に使用していない。

## 4. 検証結果

| 検証 | 結果 | 原証拠 |
|---|---|---|
| Quality Full | 終了コード0、11工程PASS、pytest 2,568件成功（869.42秒）、smoke 1件成功 | `evaluation_results/quality-f869f407abec47ce875a03f99436f7ed/quality.json`、SHA-256 `8e88f8d8e4614793c045cd2a6f3739011cbf778a98ae6922b98b4bc93de6fd1a` |
| Candidate-C Research Full | 終了コード0、`scope=research-full`、13工程PASS、pytest 2,568件成功（848.70秒）、research suite 2件成功、登録資産`phase10b-frozen-candidate`照合成功 | `evaluation_results/quality-59cb09a4687c4d74a16353db3f191b7d/quality.json`、SHA-256 `45f9a4afad421ce1f93535f7d8bf3bcae86a84d92b02312404b377e271ae8874` |
| 正式設定の検証 | `plan` 成功（`ready=true`）、`register` 成功、登録内容を再照合 | `evaluation_results/submission-c/20261217-01/registration.json`、SHA-256 `b8295aea46b9f315525a4138969dc2ca8b3a47aa59a87d58c2799ab2a535b9d4` |
| 統合・CI | `origin/main` push済み、GitHub Actions `Quality` run 143 が `success` | https://github.com/nonnhjleno/reversi-ai/actions/runs/49986452866 |

両Quality実行のsource fingerprintは139ファイルで一致し、`verify_quality_report` による現在sourceとの照合に成功した。pytest対象は通常Fullと同じで、研究suiteは別工程として実行された。

## 5. 未実施・次の工程

- 本番対局の起動（`launch` / `run`）と100局の取得は、指示により実施していない。登録済み状態で停止している。
- 実行時は、AC電源・バッテリー残量・性能canaryの安全条件をCandidate-Cランナーが検査する。起動は運用者が行い、その前に設定・source・資産hashが変わっていないことを確認する。
- 登録済み状態のため、本番起動の前に `plan` が `ready=true` を返すこと、対象source（`reversi_player/`）と設定・序盤資産hashが登録時と一致することを確認する。
- 実AC/バッテリー/スタンバイ環境での長時間検証と、提出サーバーでの実機互換性・時間・メモリ確認は別途必要である。
