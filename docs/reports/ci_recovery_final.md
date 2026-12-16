# CI Recovery 最終報告

## 1. 復旧判定と対象

**CIは復旧した。** [PR #33](https://github.com/nonnhjleno/reversi-ai/pull/33) で修正が `main` の `67f28a83f21d589a2de0498dd7c2b6562c874acb` に統合され、PRの [Quality Run #140](https://github.com/nonnhjleno/reversi-ai/actions/runs/49854081177) と統合後の [Quality Run #141](https://github.com/nonnhjleno/reversi-ai/actions/runs/49854916712) が成功した。ローカルの通常FullとCandidate-B用Research Fullも、それぞれの実行環境で成功した。

品質証拠には、ローカル検証時と現在の `main` の実ファイル間で改行コードに起因する17件のfingerprint不一致が残る。CIの実checkoutとのバイト単位の同一性、GitHubの保護規則の詳細、CI artifactの長期保管は未確認である。Candidate-Cの実験・採用には、別途7節の条件を満たす必要がある。

### 復旧作業の来歴

- 開始時のローカル `main` は `64e2f4e0dd66e86e523d3991a634c0db1efb53da`、当時のGitHub上の `main` は `6c99ccbae1db4fee3307330c966788d4e3f0a3dd` で、ローカルが10コミット先行していた。
- 作業には既存の `research/ci-recovery` worktreeを使った。開始HEADは `5a65950f07a8dabf827c5e88268cf922d4b78bdc` で、Ordering-3の記録を取り込んだmerge commitだった。
- 最終報告の更新では `AGENTS.md` と現行の[ハーネス運用手順](../ハーネス.md)に従い、Gitの状態、PRとActionsのメタデータ、保存済み品質証拠、文書内リンクを照合した。

## 2. CI履歴と障害原因

GitHub ActionsのQuality workflowは、[Run #126](https://github.com/nonnhjleno/reversi-ai/actions/runs/49119418123)（`49119418123`、`f6656df50d957f4c2ba3862dfda40d114c7ff66c`）で成功し、[Run #127](https://github.com/nonnhjleno/reversi-ai/actions/runs/49131084840)（`49131084840`、`240e06290fe3512aec1ee1d8121d7cb215d6e17c`）で初めて失敗した。[Run #139](https://github.com/nonnhjleno/reversi-ai/actions/runs/49622992759)（`49622992759`、`6c99ccbae1db4fee3307330c966788d4e3f0a3dd`）は確認できた最新の失敗であり、#127から#139まで13回連続で失敗している。

Run #127のquality job `151134103465` はdependencies、lint、format、typingを通過し、pytestがexit 1で562.40秒後に終了した。後続smokeは成功したが、必須pytest失敗により全体は失敗した。Run #139のquality job `152823074758` も同じ工程構成でpytestがexit 1となり564.37秒後に終了し、smokeは成功した。両runのログはtimeoutではなくpytest失敗を示している。診断artifactはRun #127で `16684205333`、Run #139で `16920857241` として登録され、保持期間は7日だった。

両runのpytest診断artifactを取得し、`pytest.txt` とJUnit XMLを確認した。Run #127は2241件中3 failed・2238 passed・0 skipped、Run #139は2487件中4 failed・2483 passed・0 skippedだった。失敗nodeは次のとおり。

| run | 失敗nodeと観測結果 |
|---|---|
| #127 | `test_fixed_depth_search_matches_candidates_on_distinct_smoke_position`: frozen candidate `F` のworkerで `ModuleNotFoundError: No module named 'reversi'`。`test_actual_genmove_smoke_runs_both_candidates_in_separate_processes`: 登録先の凍結ZIP `D:\a\sb\submissions\phase10b\ranger-phase10b-fixed-bb-d6-20261201-bf84ab2.zip` が `FileNotFoundError`。`test_current_process_policy_is_readable_and_unmodified`: 実値 `16384` に対し `0x20`（32）を期待して失敗 |
| #139 | 上記3 nodeに加え、`test_registered_candidate_b_population_selects_exactly_fifty_pairs` が `D:\a\submission-b\20261214-01\eligible-held-out-population.json` の `FileNotFoundError` で失敗 |

診断artifact: [Run #127 pytest diagnostics](https://github.com/nonnhjleno/reversi-ai/actions/runs/49131084840/artifacts/16684205333)（GitHub digest `sha256:c27be39d4049428e95047e53dd36fc52a798d2b1913301b18d526b5b4de7bb2a`）、[Run #139 pytest diagnostics](https://github.com/nonnhjleno/reversi-ai/actions/runs/49622992759/artifacts/16920857241)（`sha256:5a8b97633cb0bb76de8e22fc19a2a1ece681623a89556608587adc09a1a3b6db`）。これらは期限付きartifactであり、恒久保存物ではない。

### 根本原因と症状の切り分け

1. **公開凍結ZIPの未供給**: 旧テストは設定ファイルからcheckout外の固定ZIP pathを組み立てていた。Run #127の診断artifactではgenmove smokeがそのpathのZIPを開けず、CI workflowにも資産を取得するstepがない。clean checkoutに実ファイルが用意されないことが確認でき、資産供給が根本原因である。
2. **workerの `ModuleNotFoundError`**: 旧 `_fixed_worker` は凍結ZIP pathを `sys.path` に追加してから `reversi` 等をimportしていた。Run #127/#139では別の凍結ZIP利用testが同じ候補ZIPの欠損を報告しており、workerのimport failureは同じ未供給資産に由来する下流症状と判断できる。pathの不足を示す証拠があるため、別個のimport-root障害が原因だったとは確認できない。ただし、未供給以外のZIP内部レイアウトの問題を過去の失敗だけから排除するものではない。現修正では公開ZIPを不変commitから供給し、実物worker検証とmodule loaderのarchive path照合を分けて確認する。
3. **Candidate-B非公開資産の欠損**: 旧通常pytestに真正なCandidate-B populationを読む検査が含まれていたが、GitHub runnerに非公開資産は存在しない。これは公開凍結ZIPの供給問題とは別の資産境界の問題である。通常Fullから真正データ検査を外すだけではなく、Candidate-B専用Research Fullへ対応付け、合成fixtureで検証可能な選択ロジックを通常Fullへ残す。
4. **Windows priority classの前提違反**: 旧読取テストは現在プロセスが `0x20`（Normal）であると固定していた。CIで観測された値 `16384` は `0x4000` であり、読取機能の環境値と正式実験のNormal条件を同じテストに混在させていた。現修正は読み取り値の検査と実験開始条件を分離する。正式Environment Calibrationは引き続きNormal以外を拒否する。

この分類はGitHub Actionsのrun metadata、失敗job log、pytest診断artifact、失敗時commitのソース経路に基づく。#127/#139のrun metadataはQuality workflowがそれぞれ `240e062...` と `6c99ccb...` のcommitで失敗したことを示し、artifactはfailure nodeと実際の例外を示す。後者を修正ブランチの挙動と混同しない。

## 3. Copilotによる修正と確認

### 研究資産のmanifestと供給

[`configs/research_assets.json`](../../configs/research_assets.json) は相対path、SHA-256、用途、由来を資産単位で保持し、CI group、research suite、test IDごとの要件を定義する。[`tools/research_assets.py`](../../tools/research_assets.py) は個別rootから各資産を解決し、欠損・hash不一致・manifest不備を失敗として返す。あるrootで見つけたhash不一致を別rootの候補で隠さない。

GitHub Actionsは公開凍結候補を不変commit `fb908332e51645cc20bd6bfc476d93632674ef84` からsparse checkoutし、登録hash `5f7ab8381d5782149bb2a38e94c10043cc8f7336f00f134c46813b8ca4146196` をpreflightする。Candidate-B populationはローカルの許可済みResearch rootからのみ解決し、CIへ送らない。独立評価用データ、教師データ、その他非公開資産の内容をGitやCI artifactへ含める変更は行っていない。外部保管先や新規サービスも導入しない。

`CORE_MARKERS` はseries別の集合として扱う。すべてのmarkerが一つのrootに存在することを要求せず、`root_hint()` は存在数の多い出力候補を返すだけで、資産の検証はasset単位のpreflightが担う。synthetic fixtureは複数root・hash・欠損・不一致の一般機能を検証する。真正なCandidate-Bの再現はResearch Fullで別途検査する。全markerの実資産が存在することやその再現性を、synthetic testの結果から主張しない。

### 凍結workerとimport境界

[`tools/environment_calibration_measure.py`](../../tools/environment_calibration_measure.py) はworker用の凍結ZIPが存在すること、ZIPとして読めること、必要moduleがZIP直下にあることを検査する。ZIPを `sys.path` のimport rootとして使い、読み込んだ各moduleのloaderが同じZIPを指すことを照合する。workerは別CPython processで起動し、cwdから現行 `reversi` を代替importする経路を許さない。外部Player向けの展開directoryはZIP import rootとは別に扱う。凍結ZIP自体は変更していない。

合成ZIPを使う単体テストは不足module、欠損ZIP、directory誤用、現行sourceへのfallback拒否を検査する。別途、実際の公開凍結ZIPを使う固定深度照合と、F/MTの独立processによるgenmove smokeを実行した。実物統合は合成fixtureの成功とは別の証拠として扱う。

### 優先度とAC条件

`_process_policy()` はWindows APIから現在のpriority classとaffinityを読むだけで、値を変更しない。読み取り回帰は実行hostのpriority値を固定せず、Normal以外の値を読めることと読み取り前後の不変を確認する。一方、正式実験入口の `_require_normal_priority()` は `NORMAL_PRIORITY_CLASS` 以外を拒否し、安全条件は維持する。

Ordering-3では `PowerPolicy(require_ac=True)` を指定する。起動時、pair開始前、各gameの開始・終了および着手境界、pair終了時に電源状態を確認する。着手境界ではWindowsの状態読取りを1回行うが、固定間隔の常時監視ではない。探索・応答待ち中の切断は次の境界まで検知されない場合があり、短時間の逸脱をすべて検出するとは保証しない。検知時は時刻、pair、leg、境界、取得できた状態を保存する。完了した違反pairは診断対象とし、未完了の違反attemptはresumeで自動再試行しない。正常CanaryはAC条件違反を相殺しない。

## 4. 通常FullとResearch Fullの保証範囲

CIは通常のQuality Fullを使用する。Quick／Standardの結果はローカルでの短時間の確認に使う。CIの `quality` jobはWindows `windows-latest`・CPython 3.13.5で公開資産をpreflightした後、既存の `python -B tools/quality.py` を実行する。Quality Fullの11必須工程、strict対象と全pytestを維持する。Compatibilityは提出環境の一次資料・実機確認で別に判定し、CI成功から推定しない。

`python -B tools/quality.py --research-group research-candidate-b` は通常Fullをすべて実行し、さらに研究資産preflightとsuiteに列挙したResearch test IDを加える。通常Fullの必須stepを省略せず、出力のscopeは `research-full` となる。Candidate-Bのrun/resume入口はResearch Full証拠を要求し、scope、全必須stepの終了値と成功状態、`model_errors`、現行source fingerprint、test IDとsuite、資産の登録hash・実bytes hash、publicationを照合する。`passed=true` の単独判定や通常Full証拠では起動できない。過去のquality証拠は新契約に合わせて書き換えない。

通常Fullは、公開凍結ZIPを用いた実worker検証、通常テスト、独立Smokeなど、公開checkoutと許可された公開資産で検証できる範囲をカバーする。Research Fullの追加保証は指定したsuiteの登録資産とテストに限られる。今回の対象はCandidate-Bの真正populationによる50件の選択とSmoke用populationとの分離である。正式な棋力評価と提出環境での互換性は、それぞれの手順で確認する。

テスト配置は次のとおり。

| 変更前または検査対象 | 現在の配置とgate | 判断 |
|---|---|---|
| 資産解決の欠損・hash不一致・別root | `tests/test_research_assets.py`、Quality Full | synthetic fixtureで通常Fullから検査。真正資産不要 |
| 旧 `test_all_registered_historical_markers_resolve_independently` | suite-wideの真正asset存在検査を廃止。`test_root_hint_does_not_require_all_core_markers_in_one_root` と `test_core_markers_resolve_independently_across_synthetic_roots` をQuality Fullに追加 | clean checkoutで無関係な非公開seriesを要求しない。一般的な複数root動作は全CORE markerのsynthetic fixtureで検査。これは実歴史資産の完全存在確認ではない |
| Candidate-B登録populationの実再現 | `research_tests/test_historical_assets.py::test_registered_candidate_b_campaign_uses_registered_assets`、Research Full | 非公開の真正populationをローカルでpreflightし、50件選択とSmokeとの分離を検査 |
| Research suite/testと資産対応 | `test_candidate_b_research_suite_assets_resolve_independently`、Research Full | suiteのtest ID・資産IDがmanifestに明示され、全必要資産が解決することを確認 |
| 凍結workerのimport境界 | `tests/test_environment_calibration_worker.py` と `tests/test_environment_calibration_measure.py`、Quality Full | synthetic worker testと公開ZIPの実物統合を区別 |
| priority読み取りと正式Normal条件 | `tests/test_environment_calibration_measure.py`、Quality Full | 実環境値に依存する固定期待を除き、正式入口の不適格拒否を維持 |
| Research Full証拠のscope、gate失敗、Candidate-B起動拒否 | `tests/test_quality.py`、`tests/test_submission_candidate_b_setup.py`、Quality Full |通常FullとResearch Fullの混同・品質証拠不足を拒否する |
| AC接続条件、違反証拠、再開 | `tests/test_experiment_environment.py` およびpair再開回帰、Quality Full | AC未接続・取得不能・対局境界違反・不完了pair自動再試行を検査 |
| CI workflowの必須Full・bypass拒否 | `tests/test_ci.py`、Quality Full | workflow trigger、公開資産preflight、Full必須・失敗隠蔽禁止を構造検査 |

「旧testの変更」は資産内容の検査をskip扱いにしたものではない。通常Fullで再現可能な一般動作をsynthetic fixtureへ置き、研究固有の真正Candidate-B再現はResearch Fullへ割り当てた。外部資産がない状態を成功扱いにせず、対応suiteを指定したResearch Fullでは欠損・hash不一致が失敗する。

## 5. GitHub ActionsとPR #33の統合

[PR #33](https://github.com/nonnhjleno/reversi-ai/pull/33) は2026年12月17日02:07:18（JST）にマージされた。統合コミット `67f28a83f21d589a2de0498dd7c2b6562c874acb` の第1親は旧 `main` の `6c99ccbae1db4fee3307330c966788d4e3f0a3dd`、第2親はPRのhead `99b3ab27ed24d5194ecd19e281d4d6f06d0ce2cf`。GitでPR headと統合コミットのツリーが一致することを確認した。Ordering-3の報告と11,428,195バイトの原証拠archiveも統合された。既存inventoryでは独立評価用データと教師データをarchiveの収録対象から外しており、Candidate-Bの非公開populationはローカルの許可済みrootから参照する。

| Quality workflow | 対象 | 結果 |
|---|---|---|
| [Run #140](https://github.com/nonnhjleno/reversi-ai/actions/runs/49854081177) | `pull_request`、PR #33、head `99b3ab2` | `completed / success`、[quality job 153620980262](https://github.com/nonnhjleno/reversi-ai/actions/runs/49854081177/job/153620980262) 成功 |
| [Run #141](https://github.com/nonnhjleno/reversi-ai/actions/runs/49854916712) | `push`、統合後の `main` `67f28a8` | `completed / success`、[quality job 153623911654](https://github.com/nonnhjleno/reversi-ai/actions/runs/49854916712/job/153623911654) 成功 |

両runとも、公開凍結ZIPのcheckout、資産preflight、通常Full、pytest診断と品質証拠のアップロードが成功した。GitHub APIでジョブ・工程の結論とartifactの登録を確認した。今回の認証なしの照会では、artifact本体はHTTP 401、job logはHTTP 403で取得できなかった。CI側のpytest内訳と実checkoutのfingerprintは未照合である。

| run | pytest診断 | 品質証拠 | GitHub上の保持期限（JST） |
|---|---|---|---|
| #140 | [17027412350](https://github.com/nonnhjleno/reversi-ai/actions/runs/49854081177/artifacts/17027412350) | [17026379656](https://github.com/nonnhjleno/reversi-ai/actions/runs/49854081177/artifacts/17026379656) | 2026年12月24日02:18頃 |
| #141 | [17028925312](https://github.com/nonnhjleno/reversi-ai/actions/runs/49854916712/artifacts/17028925312) | [17027274261](https://github.com/nonnhjleno/reversi-ai/actions/runs/49854916712/artifacts/17027274261) | 2026年12月24日02:21頃 |

### Branch protectionの確認範囲

GitHubのブランチAPIは `main` を `protected=true` と返した。保護詳細APIはHTTP 401で、ブランチに適用されるrulesetの公開APIは空配列だった。この応答とPRの統合実績からは、必須status checkの正確な名前や適用元、最新のbaseへの追随を強制するstrict設定、レビュー要件、管理者・bypassの扱い、merge queueの要否を確定できない。workflowに `merge_group` が定義されていることと、merge queueが必須であることは別途確認する。

## 6. 実施したローカル検証

作業ディレクトリは `evaluation_results/worktrees/ci-recovery`、Pythonは直接インストールしたCPython 3.13.5。対象ブランチは `research/ci-recovery`。

| 検証 | 結果 |
|---|---|
| CPython・worktree | CPython 3.13.5、`research/ci-recovery` の既存worktree。実験runnerを検出せず、開始時のC:空き容量は171,562,987,520 bytes |
| Ruff lint / format | `ruff check .` 成功、104 files already formatted |
| strict mypy | 68 source files、エラーなし |
| CI assets preflight | 成功。公開凍結ZIPの登録hash一致 |
| 対象回帰 | `tests/test_ci.py`、asset/worker/AC/quality/Candidate-B関連7ファイル、284 passed。公開凍結ZIPを使うworker testも含む |
| Quality Full | 11 stepsすべて成功。pytest 2,530 passed、0 failed、0 skipped、独立Smoke成功。scope `full`、135 source hash、start/end一致。`quality.json`: `evaluation_results/quality-486f6fc88b1f43638f008f0e113d09bf/quality.json`、SHA-256 `ce64e193e2e1580be8d26dfb6b50ffb90b8d5ef25c46101c9a45f5b677effdaf` |
| Research Full | 13 stepsすべて成功。通常pytest 2,530 passed、Research suite 2 passed、合計0 failed・0 skipped。scope `research-full`、135 source hash、start/end一致。quality JSON: `evaluation_results/quality-92187942c0cb4e758eb5afb2c194784c/quality.json`、SHA-256 `9ef3ec4c531af7a93811acac3483fc75d253d9aa15bb1d7cdff369c6899eafdc` |
| Research資産 | Candidate-B suiteの4資産を個別にpreflightし、manifestと実bytesのhash一致を確認。非公開資産はローカルrootから読み、Git/CIへ複製していない |

Research Fullで照合したmanifest SHA-256は、公開凍結ZIP `5f7ab8381d5782149bb2a38e94c10043cc8f7336f00f134c46813b8ca4146196`、Candidate-A2 runtime `904c57ce7f484bbff2625356fa6570ddd6448678cc8a27723b36b039308f5164`、Candidate-B held-out population `581f4669ad782cf0cb25a5055a90d4392e93979e5b45074e5f51e4b960fd62e0`、Candidate-B smoke population `89292c86b1bc90d71468c9361b1e851c98129c324f10f0b0b9830a6dcae736b1` である。非公開資産の実bytesはローカルに保持し、ここでは内容を記載しない。

最初の対象回帰実行では、CLI test stubが追加された `research_group` keywordを受け取らない問題4件と、clean checkoutに展開済みでないOrdering-3 raw fileへのMarkdownリンク1件を検出した。test stubは公開CLI契約に合わせてkeyword引数を受け、CLI testは `quality.main([])` と明示してpytest自身のargvを混入させないようにした。Ordering-3報告は値・結論・原証拠を変えず、raw fileの参照をコミット済みarchiveとinventoryに結び直した。修正後は対象回帰284件、Quality Full、Research Fullが成功した。

### 保存証拠の照合と17ファイルの改行差

2件の `quality.json` は実行時のworktree配下に保存されている。記録のSHA-256、予定工程と実行工程の一致、全工程の終了値0、空の `model_errors`、JUnitの件数、publicationを再照合した。既存の `verify_publication` は両方ともエラー0件だった。Research Fullでは登録した2つのtest IDが実行され、4資産の登録hashと実測hashが一致した。

両Fullの実行開始・終了時のfingerprintは同じ135ファイルで一致し、現在の `evaluation_results/worktrees/ci-recovery` の実バイトでも全件一致した。これを統合済みのローカル `main` の実バイトと比較すると、118件が一致し、17件が不一致だった。17件はCRLFをLFに正規化して比較するとすべて一致した。Git for Windowsのsystem設定は `core.autocrlf=true` で、同一コミットでもworktreeによって改行コードが異なっていた。

不一致の17ファイルは次のとおり。

- `102400-games/data.py`、`pytest.ini`、`reversi_01.py`
- `harness/__init__.py`、`harness/openings.py`、`harness/protocol.py`、`harness/search_budget.py`、`harness/seeded_player.py`
- `tests/fixtures/fault_player.py`、`tests/test_ai_compatibility.py`、`tests/test_invariants.py`、`tests/test_ordering_2.py`、`tests/test_ordering_3.py`、`tests/test_result.py`
- `tools/__init__.py`、`tools/evidence_plugin.py`、`tools/ordering_2.py`

現行の証拠照合は実バイトのSHA-256を要求する。正規化は原因の確認にのみ使用した。既存のローカル結果は実行時のworktreeに対するPASSとして保全し、統合済みローカル `main` やCIの実checkoutに対する同一バイトの証拠としては扱えない。CIの復旧判定は、統合コミットを対象としたRun #141の通常Fullの成功に基づく。

## 7. Candidate-Cへの引き継ぎ条件

1. 準備作業を再開するときは、`evaluation_results/worktrees/candidate-c-preparation` の `research/candidate-c-preparation`（確認時HEAD `fa06c69`）と統合後 `main` との差分を確認する。既存の未追跡 `tools/submission_candidate_c.py` を保全し、他の作業や原証拠への影響を確認してから統合内容を取り込む。
2. 実験起動前に、Candidate-Cの対象コミット・実バイト、登録した設定・資産とhash、現行の実験契約が求める品質scope・証拠の一致を確認する。研究固有の資産が必要なら、そのsuiteとtest IDを決めて対応するResearch Fullで検証する。今回のResearch Fullの対象は `research-candidate-b` である。品質証拠のfingerprintが一致しない場合は、対象のcheckoutで必要な検証を取り直す。
3. [Ordering-3の最終報告](ordering_3_final.md)からは、`adap-d3-ekh-m1` を第一比較候補、`adap-int-ekh-m1` を対照候補として引き継ぐ。R1は開発スクリーニングで、AC電源条件に合わないペア開始が確認されている。正式独立評価には、別の事前登録、未使用の独立序盤とseed、固定相手と先後の入れ替え、実験環境条件の確認が必要である。採用・提出前に提出サーバーの仕様と実機での互換性・時間・メモリも別途確認する。

## 8. 将来の改善・worktree整理候補

- **再現性**。対象ファイルの改行方針を `.gitattributes` やcheckout手順で明示し、新しいcheckout同士の実バイトを照合する。公開凍結ZIP、固定baseline、履歴上のhashへの影響を先に確認する。将来の実行分に適用し、過去の証拠は元のバイトで保存する。
- **CI環境**。CPythonは3.13.5固定だが、`windows-latest` のrunner imageは更新され、推移依存全体のlockfileやActionのcommit SHA固定もない。runner metadataの記録、推移依存の固定、Action SHA pinを改善候補とする。jobの45分とpytest工程の3600秒の上限も実測に基づいて見直す候補とする。今回の失敗はpytestのテスト失敗として記録されている。
- **証拠保存と保護規則**。7日保持のCI artifactについて、アクセス権のある環境で必要なログ・JUnit・品質証拠を期限内に取得し、digest・run・commitとの対応を記録する。長期保管の対象と場所を決め、非公開の独立評価・教師データは許可済みの研究用保管先に置く。branch protectionの詳細は権限のあるアカウントで照合する。
- **worktree整理**。`evaluation_results/worktrees/ci-recovery`（`docs/ci-recovery-final-evidence`、確認時HEAD `67f28a8`）は復旧後の整理候補である。Gitの通常状態表示に出ない `evaluation_results/quality-*` や `evaluation_results/runs/` が残っている。品質JSONとその参照先をまとめて棚卸しし、現行のpublication検証と復元手順を確かめてから取り外しを判断する。
- **ほかの履歴worktree**。`evaluation_results/worktrees/main-integration` と `evaluation_results/worktrees/codex-test-optimization` はHEADから `main` への取り込みを確認できたため、棚卸しの候補に含める。`main-integration` にはOrdering-2関連を含む未コミット・未追跡の作業があるため、先に保全する。両worktreeについて無視対象、稼働中のプロセス、関連PR、復旧用の参照を個別に確認する。Candidate-C準備用worktreeは未追跡の作業があるため保全対象とする。worktreeの取り外しとブランチ参照の削除は個別に判断し、ブランチやtagの削除には明示承認を得る。

## 9. 終了判定

PR #33の統合、Run #140・#141の成功、ローカルの通常FullとCandidate-B用Research Fullの保存証拠の照合をもって、CI Recoveryを終了する。17ファイルの改行差、CI側の実バイト照合と証拠の保管、branch protectionの詳細は残件として記録した。Candidate-Cは7節の条件に従い、実験と採用を判断する。
