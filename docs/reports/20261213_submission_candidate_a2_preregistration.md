# Submission Candidate-A2 事前登録

実験IDは `20261213-01`。Candidate-Aで用いたMTと凍結提出候補Fを、新規12序盤ペア・先後交換の計24局で比較する。これは一度だけの開発比較であり、Candidate-Aの判定は変更しない。結果レビュー前にMTを正式採用せず、独立評価100局も開始しない。

事前登録設定は [機械可読設定](../../benchmark_sets/submission_candidate_a2/20261213-01.json)、本番・Smoke序盤と重複監査は `evaluation_results/submission-a/20261213-01/` に保存する。設定SHA-256は `521b628a25c6cdad09c38785185f3dc0944c026e2bc8cd39feba94d9b8e40b56`。登録後の入力・ソースハッシュは `p/registration.json` と `s/registration.json` を正本とする。

## 対象と固定条件

| 対象 | 今回使う資産 |
| --- | --- |
| F | Phase 10-B凍結ZIP。ZIP SHA-256 `5f7ab8381d5782149bb2a38e94c10043cc8f7336f00f134c46813b8ca4146196`。保存用提出ブランチは変更しない。 |
| MT | 高速化済みBitboard、固定Manual W0、時間優先型反復深化。W0は `(100, 32, 5, -6, 25, -35, -12, 0)`。Depthランタイムと実行設定はCandidate-A登録値をそのまま使う。 |

R6を実行せず、評価関数・探索・設定を変更しない。直接Windows CPython 3.13.5、直列、独立refereeを使い、起動5秒・通常応答1秒・genmove外部10秒、運用目標7秒、内部6.5秒を維持する。Fの内部探索診断は取得不能と記録する。

## 序盤の事前固定と重複監査

生成seed `202612130701`、選択seed `202612130711`で12配置の開発序盤を512件生成した。A1登録に列挙された417履歴ファイルを実SHA-256で照合し、そこから2,354 case ID・59,170 D4軌道IDを再抽出した。A1監査にある追加13序盤との和集合は59,183軌道で一致した。履歴母集団とA1の本番・Smoke序盤を除外した後の候補から本番12件、別Smoke1件を固定した。候補生成512件中、履歴case/D4軌道との重複は0件、本番のA1序盤との重複も0件。既存held-out母集団は171個の異なる母集団ハッシュを含む履歴資料から抽出して照合した。

監査JSON SHA-256は `782450b0e57488afe8843fbb063407ea790f88c5805adab22e56c3093f503d09`、本番・Smoke pools JSON SHA-256は `ebee103879a9bb1abf725bdb2120b4284b03aad1ae02b5fb40cfb7e05a0862b2`、適格候補母集団SHA-256は `40a46458298739ca46adaa1d7ea9615558d188bcf9a7ed13f3c7ceecd464f631`。序盤生成・選択・照合の4資産は [A2事前登録アーカイブ](20261213_submission_candidate_a2/submission_candidate_a2_preregistration_assets.tar.gz)（SHA-256 `3f6bdf956abe17dfed710191d1f719aa8fe248982d732209457588a7d9a617ce`）と [inventory](20261213_submission_candidate_a2/submission_candidate_a2_preregistration_assets_inventory.json) に保存した。教師特徴キー監査は再実施していない。A2は既存開発・held-outの序盤ID照合を行い、教師ラベルや評価値は選定に使わない。

本番は12ペア×先後2局=24局、Smokeは本番集合と異なる1序盤×2局。対局seed、審判選択seed、bootstrap seedはそれぞれ `202612130731`、`202612130732`、`202612130733`。

## 環境監視と停止

Candidate-Aの保存ログ36ペアではCPU比上限1.20超過が15ペア、CPU比中央値1.102、最大4.489だった。電源層はAC 20、バッテリー15、判定不能1。OS全体CPU負荷の中央値は約14.8%。S1の5/12 CPU不安定ペアによりCandidate-Aは環境条件未達のままである。ログにプロセス別CPU負荷、CPU温度・実クロック・throttle理由がないため、背景処理、熱、電源管理のどれが主因かは特定できない。AC/バッテリー層は混在しており、同じ構成で層を比較するだけの一致条件もない。A1では約9時間のWindowsスタンバイを挟んだ局で `genmove` timeoutが発生した。

A2ではCPU比1.20を維持し、AC接続を必須にしない。バッテリー残量20%以下では停止し、20%超なら安定条件を満たす限り実行を許す。各ペア開始前に同じ電源・節約モード層でCPU測定値を2回確認し、同一先後交換ペアの電源層を揃える。ペアの前後・着手境界で電源、CPU、全CPU負荷、メモリ、スタンバイイベントを記録する。

Windowsの `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` を実験プロセスの実行中だけ使い、終了・例外時は `ES_CONTINUOUS` で解除する。これはプロセス内の一時要求であり、恒久的な電源設定は変更しない。利用者の明示的なスリープを妨げない。standby前後にまたがるペアでgenmove timeoutが出た場合は通常性能測定から除外し、イベントID・時刻・timeout原証拠を保存する。

環境異常による再試行は1ペアにつき最大1回とする。再実行を認めるのは、環境監視が記録した環境停止（例: CPU比超過・安全電源停止・スタンバイ観測不能）またはペア時間内に確認されたWindows standbyイベントとgenmove timeoutの組合せだけである。後者は元の不成立試行を `environment_retry_evidence.json` に残し、別attemptとして識別する。勝敗、不正着手、環境証拠のないAI timeout、プロトコル異常を理由に再実行しない。上限を超えて自動再試行しない。明示停止やバッテリー残量低下を優先し、安全なペア境界で停止・再開する。

## 指標と進出条件

Candidate-Aの集計器で勝敗、勝ち点率、平均石差、黒白別、序盤ペア別、ペア単位20,000回bootstrapの95%参考区間、MTの探索深度・応答時間・7秒目標超過、プロトコル、安全、電源層、CPU比、環境異常、試行数を算出する。Fの内部探索指標は取得不能とする。A1結果は別記の参考結果に留め、A2の数値へ合算しない。

Candidate-Bの独立評価候補へ進む条件はすべてANDで判定する。正常な24局がそろうこと、勝ち点率55%以上、平均石差が正、全ペアが環境条件を満たすこと、評価適格性・安全条件を満たすこと、プロトコル違反と7秒目標超過がないこと。環境未達、対局安全性、棋力数値の各理由を分けて結論する。条件を満たしてもA2のみで正式採用しない。

既存 `harness_contracts.md` の正式単独評価はconfirmatory/source schema 5、全予定局のcoverage、測定source整合、固定探索設定等の要件をANDで要求する。A2はその正式評価契約を置き換えず、記述的な開発比較としてCandidate-B候補の選定にのみ使う。正式な独立評価は別登録の未使用50序盤・100局で実施する。

## A1結果と原証拠の保全

Candidate-AはMT対Fで16勝8敗、勝ち点率66.67%、平均石差+10.42石だったが、S1の12ペア中5ペアでCPU比が1.20を超えたため、当初の進出判定は環境条件未達のまま維持する。A1原証拠716ファイル・97,556,385 bytesを、各ファイルSHA-256入りinventoryとともに [圧縮保全](20261213_submission_candidate_a2/submission_candidate_a_original_evidence.tar.gz) した。圧縮ファイルSHA-256は `e135ba3226972312b16ca58c3e81387b413fbfe460c9b6715dff7bde6f17d3c5`、[inventory](20261213_submission_candidate_a2/submission_candidate_a_original_evidence_inventory.json) を解凍後の照合に使う。

## 実行コマンド

リポジトリルートのPowerShellから以下を使用する。Smokeと本番は別の序盤集合であり、Smoke確認後に本番を一度だけ開始する。

```powershell
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
$study = 'tools.submission_candidate_a'
$config = 'benchmark_sets/submission_candidate_a2/20261213-01.json'
& $python -B -X utf8 -m $study --config $config plan
& $python -B -X utf8 -m $study --config $config --smoke run
& $python -B -X utf8 -m $study --config $config --smoke analyze
& $python -B -X utf8 -m $study --config $config run
& $python -B -X utf8 -m $study --config $config status
& $python -B -X utf8 -m $study --config $config pause
& $python -B -X utf8 -m $study --config $config resume
& $python -B -X utf8 -m $study --config $config analyze
```

`resume`は停止した同一登録の再開専用であり、新しいcampaignや再試行実験を作らない。停止状態は `status` と `stop-*.json`、再開前の例外は停止ファイルに保存する。

## Smoke開始前の実装修正

最初のSmoke起動は、初回ペア用ディレクトリがまだない状態でattempt一覧を読もうとして `FileNotFoundError` になった。初回登録のソースcommitは `0c5122e`。この失敗はペア収集前に発生し、対局数0、attempt数0で、成績データはない。初回登録・F展開物・コンソールエラーを [preflightアーカイブ](20261213_submission_candidate_a2/submission_candidate_a2_smoke_preflight.tar.gz)（SHA-256 `428455433ee1d6632664ae76da56d0913648946f631c454b175e967c17fb587d`）と [inventory](20261213_submission_candidate_a2/submission_candidate_a2_smoke_preflight_inventory.json) に保存し、元の作業フォルダは `s-preflight-0c5122e/` へ移した。

修正は未作成のペアを空attempt一覧として扱う処理と回帰テストに限る。対局条件・序盤・seed・判定基準・再試行上限は変えない。修正後Fullは11工程すべてPASS、pytest 2,225成功・0失敗、独立smoke 1成功。証拠は `evaluation_results/quality-44f9d244ec1e49c48423f4535473bb25/quality.json`（SHA-256 `2d016b5d3558a09d50c04ef513ed956bb4560e3a9262b299e14c412a20018d09`）。修正版commitは `a150dc266f3921e2f2092059ebd78576c2c2a2a0`。このcommitから別Smoke登録を行う。これはゲーム結果を見た再取得ではなく、対局開始前の実装障害を保存したうえでのpreflight修正であり、本番24局は一度だけ実施する。
