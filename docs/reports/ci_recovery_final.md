# CI Recovery & Quality Infrastructure 検証報告

## 1. 状態と対象

この報告は `research/ci-recovery` のコード監査と検証を記録する。ローカルQuality FullとResearch Fullは成功したが、修正ブランチのGitHub Actionsとmainへの統合は未完了であり、CI復旧完了とは扱わない。

- 読み取り対象の基準: ローカルmain `64e2f4e0dd66e86e523d3991a634c0db1efb53da`
- CI Recovery作業開始時のHEAD: `5a65950f07a8dabf827c5e88268cf922d4b78bdc`
- CI Recoveryブランチ: `research/ci-recovery`
- Candidate-C Preparationのworktree: `evaluation_results/worktrees/candidate-c-preparation`。本作業では変更していない。既存の未追跡 `tools/submission_candidate_c.py` もそのまま保全した。
- GitHub上のmain: `6c99ccbae1db4fee3307330c966788d4e3f0a3dd`
- mainは作業開始時にorigin/mainより10コミット先行しており、Ordering-3の記録はCI Recoveryへmerge commit `5a65950f07a8dabf827c5e88268cf922d4b78bdc` として取り込まれている。
- 指示文に想定されたRecovery HEAD `9071ee2449515eb582f360d55070711662997939` ではなく、既存worktreeの実際の開始HEADは `5a65950f07a8dabf827c5e88268cf922d4b78bdc` だった。開始時に実在するworktreeとmerge履歴を優先し、新規worktreeは作らなかった。

AGENTS.mdの絶対パスは `C:\School\2026\後期\00_授業資料\情報学演習Ｂ\AGENTS.md`、SHA-256は `1414CD0ACA7F796D424DFBA64329FB1486DE761CB91F372591054AB90EA82FC3`。指定された必読資料、品質・Git運用・原証拠保全規則を確認し、mainとCandidate-Cの作業ツリーを変更していない。`yomiyasu` はSkill loaderでは利用できなかったため、インストール済みローカルSkill本文と同梱検査CLIを使用した。最終稿は資料との照合と差分確認を実行し、完了時に状態記録をverifyする。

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

## 3. Copilot実装の監査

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

## 4. 品質ゲートとテスト対応

CIに別の「Fast」workflowは追加しない。Quick／Standardはローカルの短時間フィードバックであり、CIの必須チェックやQuality Fullの代替ではない。CIの必須jobはWindows `windows-latest`・CPython 3.13.5で公開資産をpreflightした後、既存の `python -B tools/quality.py` を実行する。Quality Fullの11必須工程、strict対象と全pytestを維持する。Compatibilityは提出環境の一次資料・実機確認で別に判定し、CI成功から推定しない。

`python -B tools/quality.py --research-group research-candidate-b` は通常Fullをすべて実行し、さらに研究資産preflightとsuiteに列挙したResearch test IDを加える。通常Fullの必須stepを省略せず、出力のscopeは `research-full` となる。Candidate-Bのrun/resume入口はResearch Full証拠を要求し、scope、全必須stepの終了値と成功状態、`model_errors`、現行source fingerprint、test IDとsuite、資産の登録hash・実bytes hash、publicationを照合する。`passed=true` の単独判定や通常Full証拠では起動できない。過去のquality証拠は新契約に合わせて書き換えない。

テスト構成の対応を次に示す。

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

## 5. CI再現性と運用上の残件

- CPythonは3.13.5に固定される。Windows runnerは `windows-latest` であり、image自体は不変ではない。
- `requirements-dev.txt` の直接依存は版を固定しているが、推移依存全体を固定するlockfileはない。
- workflow job timeoutは45分、pytest step timeoutは3600秒で、上限関係が一致していない。過去のrunは約9分半でpytestが通常終了しており、timeout変更は根拠がないため行っていない。
- quality、JUnit、pytest診断、失敗ログartifactの保持は7日であり、恒久保存ではない。
- workflowは `push(main)`、`pull_request`、`merge_group`、`workflow_dispatch` を持ち、permissionsは `contents: read`。actionはmajor tag参照で、commit SHA pinではない。
- GitHub branch一覧ではmainが `protected=true` と確認できた。一方、今回利用できたAPIでは必須status check名、strict設定、管理者適用などの詳細を読み取れなかった。HTTP 401で保護詳細を取得できないため、保護は回避せずPR経由で進める。
- Repository metadataではこのGitHub repositoryはpublicと確認した。CI Recovery branchのpushは、origin/mainにないローカルmainの10コミットも公開repositoryから取得可能にする。含まれるOrdering-3の11,428,195-byte原証拠archiveは既存inventory上、独立評価・教師データを除外している。Candidate-Bの非公開populationはローカルrootにのみあり、Git差分・CI供給対象には含めない。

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

現在の `core.autocrlf=true` はGit for Windowsのsystem config由来で、確認したsourceではindexがLF、worktreeがCRLFである。Quality evidenceのfingerprintは検査時のworktree bytesを記録し、各run内のstart/end一致は確認した。commit後に同じreportのsource hashesが検証できること、GitHub Actionsの実checkout bytesとの一致は、まだ確認していない。

## 7. GitHub Actionsと統合

現時点ではRecoveryブランチをpushしておらず、新しいPR runも起動していない。GitHub Actionsで検証済みなのは修正前のRun #126、#127、#139のみであり、Recoveryの品質結果として流用しない。mainはGitHub上で保護対象として表示され、repositoryはpublicだが、保護ルールの詳細はHTTP 401のため読めていない。次はsecret・未追跡資産・push対象の確認後にRecovery branchをpushし、PRの必須checkを確認する。保護設定の詳細を確認できない場合も直接pushで回避しない。

mainへの統合後も、origin/mainの更新、統合先source fingerprint、main上のQuality workflow runを確認する。CI成功が確認されるまで復旧完了と認定しない。今回、CI Recovery・Candidate-C・過去研究の原証拠をmerge、変更、削除していない。

## 8. 残存課題と統合後の検証手順

Research Fullに必要なCandidate-B資産はローカルの許可rootに保持する。独立評価用データや教師データのGit追加・CI供給は行わない。runner image、推移依存lock、action SHA pin、artifactの長期保管、branch protectionの詳細確認は残件であり、今回の障害復旧に必要な範囲を超えて一括変更しない。

全ローカル検証後に、以下を同じ `research/ci-recovery` worktreeで実行する。

```powershell
Set-Location 'C:\School\2026\後期\00_授業資料\情報学演習Ｂ\evaluation_results\worktrees\ci-recovery'
$python = 'C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe'
& $python -c "import platform,sys; assert platform.python_implementation() == 'CPython' and sys.version_info[:3] == (3,13,5) and sys.prefix == sys.base_prefix; print(sys.version)"
if ($LASTEXITCODE -ne 0) { throw 'CPython 3.13.5 verification failed' }
& $python -B -m tools.research_assets preflight --group ci
& $python -B -m pytest -q -p no:cacheprovider --tb=short tests/test_ci.py tests/test_research_assets.py tests/test_environment_calibration_worker.py tests/test_environment_calibration_measure.py tests/test_experiment_environment.py tests/test_quality.py tests/test_submission_candidate_b_setup.py
& $python -B tools/quality.py
$env:REVERSI_RESEARCH_ASSETS = 'C:\path\to\authorized-assets'
& $python -B -m tools.research_assets preflight --group research-candidate-b
& $python -B tools/quality.py --research-group research-candidate-b
```

Quality FullとResearch Fullの各 `quality.json` について、scope、planned/actual steps、各exit code、model errors、source hashes、test ID、asset hashes、publication結果を確認する。その後、未追跡・非公開資産がpush対象に含まれないことを確認して修正ブランチをpushし、PRまたは許可されたworkflow_dispatchでGitHub Actionsを起動する。CIは対象commitとrunを照合し、全必須job、pytest件数、preflight、凍結worker、証拠artifactを確認する。main統合は保護規則の必須条件とCandidate-C worktreeのclean状態を確認してから判断する。

現行のmainはローカルでorigin/mainより10コミット先行している。CI Recoveryとmainの統合は、GitHub上の既存main更新を再確認したうえで、最新mainのOrdering-3報告・研究計画・原証拠を保った方式を選ぶ。CI Recovery branchの成功だけでは統合後mainのCI成功を代替しない。

## 9. 終了判定

ローカルのQuality Full、Research Full、公開凍結ZIPのworker検証、対象回帰はPASSした。Recovery branchのGitHub Actions、同一commitのローカル/CI source fingerprint一致、保護条件、main統合と統合後mainのCIは未確認である。したがってGoalは検証待ちであり、CI復旧完了ではない。
