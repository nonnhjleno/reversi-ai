# Candidate-B時間制限付きconfirmatory契約改定案

## 実装状況・整合性確認（2026-12-14）

本書は固定work confirmatoryを維持して時間制限confirmatoryを追加する契約改定案と、そのローカル実装のレビュー記録である。Candidate-Bの正式登録と本番100局は開始していない。

契約案に沿って、作業ツリーでは`confirmatory-time`を汎用profileとして追加した。固定workの`confirmatory`資格条件・Hoeffding–Serfling区間・過去結果の意味は維持する。source schema 5とtrace 4は維持し、時系列・可変probe・解析specの新しい意味を識別するためvalidation contract versionを4へ更新した。

- `harness/evaluate.py`はtime予算、明示された母集合・局数・抽出seed、解析seedを要求し、同一条件の独立2回probeを記録する。着手差は時間制限profileだけで許し、probeの合法性とtrace検証を維持する。
- `harness/contracts.py`はanalysis specと条件登録の一致、実験IDに含まれる統計手順・実行順・再現性区分、case/leg順、probe trace、全必須軸を検証する。
- `harness/analysis.py`と`harness/statistics.py`は20,000回のpair bootstrap、再解析confidence、平均石差区間、time方式のbefore/after対応差を扱う。点推定値はbootstrap反復の近似平均でなく観測pair平均を使う。
- `docs/harness_contracts.md`、`docs/ハーネス.md`、`docs/harness_architecture.md`を更新した。testsには可変probeのraw traceと時間制限資格の回帰を追加した。
- 関連回帰は固定work、時間制限、可変probe、baseline-asymmetric、再解析を含めて絞り込み実行し、最終修正後の対象テストが通ることを確認した。strict mypy、Ruff lint、Ruff formatも最終修正後に成功した。
- 最終コードに対するFull `python -B tools/quality.py` は run `quality-f429f0b2b2cd4db2ac4062327a4eaaf5` で成功した。environment、model、typing scope、dependencies、lint、format、strict typing、pytest（終了値0、2,611.61秒）、独立smoke（終了値0、27.35秒）、snapshot、evidenceの全11工程が成功し、`QUALITY PASS`を確認した。先行Fullで発生した型境界・再解析・Windows短時間起動遅延の失敗を修正し、pytest watchdogを1,800秒から3,600秒へ変更した。テスト条件・assertion・品質要件は緩和していない。

## 状態

本書は契約改定の実装・整合性レビュー記録である。固定work `confirmatory` は従来条件を保ち、時間制限 `confirmatory-time` を一般profileとして追加した。Candidate-Bの正式登録・比較資産・本番100局はまだ開始していない。

本提案は、同じ時間優先型Manual MTを維持し、新しい独立confirmatory評価を可能にするためのものとする。Candidate-A/A2の登録・結果・不通過判定は変更しない。Candidate-A3は実施しない。

## 現行契約との不整合

Environment Calibrationの登録提案は、現行契約のまま新規confirmatory登録が可能と結論づけていた。しかし、Candidate-Bで固定するManual MTの時間予算と、現在の正式資格条件の不整合を考慮していないため、この点を訂正する。

現行 `docs/harness_contracts.md` §8 は、正式な固定得点資格に対し、confirmatory/source schema 5、全必須証拠のverifiedに加え、候補側のnodes/depth固定workと決定性を要求する。`harness/evaluate.py` はconfirmatoryで `equal-work` または `baseline-asymmetric`、両AIの `deterministic=true`、候補Aのnodes/depth予算を要求する。`harness/analysis.py::_formal_eligibility` もconfirmatory、schema 5、決定性、同budget policy、候補Aのnodes/depthおよび両AIの決定性を再検証する。

一方、Candidate-A2で使用したMTはManual W0、Bitboard、Alpha-Beta、時間優先型反復深化、Static Move Ordering、TT無効で、内部上限6.5秒の `depth=time` profileである。MTのこのprofileを保つには、現行confirmatoryのnodes/depth条件を満たさない。configだけをnodes/depthと記載して実行方式を偽ることも、`deployment` profileをconfirmatory資格と読み替えることもできない。

したがって、現行契約と現行コードのままでは、今回のMTを正式confirmatory適格として登録できない。A/A2の不通過は維持したうえで、MT用の独立した契約方式を追加する必要がある。

## 改定の推奨案

既存の固定work `confirmatory` はそのまま維持し、時間制限下の実用棋力を対象にする別モードを追加する。仮称を `confirmatory-time` とする。既存固定work評価の要件を緩和して共有せず、新しい推定対象と証拠の意味を明示する。

### 比較 estimand と予算

推定対象は、事前に固定したheld-out有限母集団の50序盤ペアで、同一の外部応答期限および登録済みの実機運用条件の下で観測されるMT対Fの平均勝点率・平均石差とする。これは同一nodes、同一CPU時間、同一探索量の比較ではなく、凍結Fと時間優先MTを実運用の時間制約で比較する試験である。

- 起動5秒、通常応答1秒、外部genmove 10秒、MT目標7秒を維持する。
- MT内部設定はA2と同じ6.5秒上限とし、Fは凍結ZIP内の固定設定をそのまま用いる。
- Fが先に応答する場合、残り時間を探索へ追加割当しない。
- budget policyには、候補の時間上限と凍結baselineの予算免除をhash結合して検証する専用policyを追加する。Fの免除はF ZIP/manifest hashに限定し、他のbaselineへ一般化しない。
- 外部期限、内部予算trace、実応答間隔、budget clock、全source/hashの照合を引き続き必須verifiedとする。Fの取得不能な内部nodes/depthは取得不能と記録し、推定・補完しない。

### 決定性と統計推論

時間優先探索では、同一局面でもOSスケジューリング等により期限までに完了する深度や着手が変わり得る。従って固定work版の「両候補 deterministic=true」をそのまま要求したり、決定性を確認したことにしたりしない。時間モードでは、反復probeを実施し、その一致・不一致・取得不能を状態付きで保存する。非決定性を理由に取得をinvalidにせず、実行の乱数seed、時計、電源・負荷、順序を記録する。

ただし、現行 §8 のHoeffding–Serfling有限母集団boundは、各caseの得点が固定値である推定対象を想定する。時間探索の実行揺らぎを含む運用期待値へ、この区間をそのまま流用できる根拠は現行契約にない。現行契約自身もbootstrapと非決定AIの反復分布推定を未設計事項としている。よって改定では次を必須にする。

1. 新モードの確率的推定対象（序盤母集団の標本化と実行揺らぎの両方）を定義する。
2. 推定量・信頼区間のcoverage根拠と前提を定める。50ペア各1回の二局先後交換だけで実行揺らぎを推定可能かを検証し、不十分なら必要反復または環境randomizationを規定する。
3. 20,000回ペア単位bootstrapを利用する場合は、正式区間として妥当かを独立検証し、現行Hoeffding–Serfling区間との適用範囲を区別する。事前登録の勝点率55%以上、平均石差正、区間下限条件は維持できるが、統計手続きの契約承認前に正式基準として使わない。
4. CPU Probe P0の1.20超過は補助診断のみとし、単独で資格失格・停止・再試行にしない。電源状態変化、standby等は既存の客観的証拠・停止・再試行契約で判定する。

この統計設計が承認・実装されるまでは、提案された95% pair-bootstrap下限を正式資格証明と扱わない。CIを確定できない実験結果は記述的または推定未確定として扱う。

### Source schema と資格判定

raw evidenceのsource schema 5を再利用できるかは、上記の実行揺らぎ・新budget policy・baseline exemptionを完全かつ検証可能に表せるかを調査して決める。schema 5の意味を暗黙に変えない。必要な場合はschemaを新設し、旧schemaの読取・旧資格結果を保持する。confirmatory-timeの正式資格は、少なくとも以下の独立verifiedをANDで要求する。

- 固定母集団、D4重複監査、seed、抽出、全50ペアcoverage
- gameplay、棋譜再生、独立referee、プロトコル、安全性
- MT内部時間上限、F凍結baseline hash、共有外部期限、時計・時間計測
- source/schema整合、各game/pairの生証拠と再構築可能性
- 事前に承認された統計方式とその前提
- 電源・standby・停止・retryの登録条件、最初の適格attemptの採用

資格判定、数値基準、区間、研究上の採用判断を別々に報告する。A/A2、校正、Smoke、開発局面の成績は100局へ合算しない。

## 実装・検証対象

契約改定を承認する場合の変更候補は次のとおり。実装時には依存先・モデル・schema・quality gateへの影響を追い、固定workの既存挙動と過去sourceの資格を回帰確認する。

- `docs/harness_contracts.md`：既存fixed-work modeを保ち、新mode、estimand、evidence、statistics、qualificationを追記。
- `harness/evaluate.py` / `harness/search_budget.py`：新profile/policyの事前条件と時間証拠を追加。固定work条件は維持。
- `harness/contracts.py`：schema/budget/timing/seed/source consistencyのfresh verificationを追加。自己申告の資格を信用しない。
- `harness/analysis.py` / `harness/statistics.py`：新推定対象の資格と区間を追加。新modeの不確定性を旧資格へ昇格させない。
- `tools/submission_candidate_a.py`または新しいCandidate-B orchestration：現行runnerはdescriptive設定とP0>1.20失格/retryを持つため、そのまま正式runnerとして再利用できない。共有取得/evaluate/referee/evidence機構を再利用し、50ペアのattempt管理、最大1回の客観的retry、checkpoint/resume、最初の適格attempt採用を整合させる。
- 型定義、契約fixture、AST/model checks、Quick/Standard分類、source verifier回帰、品質のFull。

必要な制御異常試験は、P0のみ超過、電源変化、low battery、standby、正常終局後の客観的環境異常、retry上限、AI fault、pause/resume、rawからの再構築を含む。正式50ペアとは別の2局smokeを最後に行う。

## 候補資産・過去判定の固定点

- FはPhase 10-B frozen ZIP SHA-256 `5f7ab8381d5782149bb2a38e94c10043cc8f7336f00f134c46813b8ca4146196`。
- MTはCandidate-A2の `20261213-01` 登録資産。W0=`(100, 32, 5, -6, 25, -35, -12, 0)`。A2登録profileの内部時間上限は6.5秒、目標7秒、外部genmove 10秒。
- Candidate-AおよびA2の不通過判定・原証拠は変更しない。独立Candidate-BはA2からの昇格でなく、新規研究とする。
- 序盤母集団とseedは本提案の承認、contract implementation、全重複監査後に、正式登録の直前に新規固定する。現時点で50ペアを確定・登録したとは扱わない。
- Candidate-A2の24局純対局3,153.26秒の線形換算は100局で約3.65時間。停止・retry・準備を含む計画値は約4〜5時間、全50ペアでretryした場合は対局分だけ約7時間18分。これは所要時間の見積りであり上限保証ではない。

## 未登録序盤集合の予備監査

本節は重複監査の対象・除外範囲を決めるための読み取り専用の予備確認であり、Candidate-Bの本番母集団、seed、選択順を確定するものではない。以下の結果からCandidate-A/A2の資格や結果を変更しない。

- A2 `opening-audit.json` が列挙する417履歴原本を現在の保存先で再hashしたところ、417/417が登録hashと一致し、欠損・不一致はなかった。台帳記載のhistorical D4 orbit 59,170件と、別記録のA1 orbit 13件を合わせて59,183件である。A2で生成した12着手・512件の候補母集団はこの履歴件数に含まれないため、全件を別途除外する必要がある。
- Phase 7の102,400局棋譜ZIPはSHA-256 `fa7ccffd0d064cab38378e09a5c9efcff2d65ae2f2daf3ed95b4d55cfd1116d2`。ZIP内pickle memberはA2監査記録のmember hashと一致した。各棋譜の先頭12配置から101,757個のD4 orbitを再構成したところ、A2履歴59,183 orbitとの重複0、A2候補512件との重複1だった。
- Phase 11 Egaroucid teacher ZIPはSHA-256 `2c2da46c343b167d2a1dfa004881ce2b792425355aeb9378b93d03fa41dcbbd5`、401,502,981 bytesで、2026-12-02の取得記録と一致した。全25,514,097行をparseし、12配置後の盤面と同じ16石のteacher行を手番相対D4 keyで照合した結果、A2の候補512件のうち8 orbit（teacher側12行）が重複した。

以上はA2の開発候補集合についての事後的な重複診断であり、A2の登録や判定を修正する根拠には使わない。Candidate-Bの候補集合は、正式登録時に新しく生成し、全417履歴原本・A1/A2選択序盤・A2生成済み512件・保全済みheld-out・開発/独立評価序盤・教師データのD4位置キーに対して再監査する。特にA2で使われた文言のteacher auditは単なる宣言で、teacher ZIP全体とのposition-key照合を意味しない。

## 契約レビュー結果と残作業

契約コード・docs・回帰テストを照合し、既存fixed-work方式の資格・Hoeffding–Serfling推定器・source schema 5入力を維持したまま、新方式のみ別のanalysis spec、pair-bootstrap、可変probe記録で検証する構造を確認した。`confirmatory-time`は、candidate Aがtime budget、明示局数・selection seed・bootstrap seed・held-out母集団を持つことを要求し、fresh source inspectionで全資格軸、probe trace/hash、実験ID、統計specの一致を再検証する。結果の完全な棋譜再現性は要求せず、登録手続きとraw証拠からの再構成可能性を区別している。Candidate-A/A2の既存記録や判定は変更しない。

このレビューで時間制限方式の契約追加自体は実装・Full検証済みとなった。Candidate-B専用orchestration、未使用held-out 50ペアの全資料D4監査と登録、CPU probeのみの非失格動作、異常注入、再試行上限、pause/resume、raw再構築、別序盤2局Smoke、資格判定CLIは別の未完了項目である。これらと最終Git公開確認を終えるまで、Candidate-B registrationを確定せず、100局も開始しない。

時間制限方式の契約・統計spec・schema 5上の検証分岐は実装し、Full品質ゲートまで確認済みである。残件はCandidate-Bの新規50ペア監査と登録、専用取得/資格CLI、環境異常・再試行・中断再開の統合検証、別序盤Smokeである。本番100局は未開始で、Candidate-A/A2の既存判定は維持する。
