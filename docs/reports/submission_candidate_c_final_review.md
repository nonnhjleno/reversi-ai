# Submission Candidate-C 最終監査・凍結候補レビュー

## 1. 判定

Candidate-C（`adap-d3-ekh-m1`、実験ID `20261217-01`）は、事前登録された正式独立評価の必須条件と統計条件をすべて満たした。**条件付き採用推奨**とし、凍結提出候補ZIPを別ブランチ `submission/candidate-c-freeze` に作成した。

条件は、①最終的な正式採用判断を利用者が行うこと、②大学提出サーバー実機でPython互換性・起動時間・応答時間・メモリを確認すること、③正式評価済みの内部6.5秒・応答目標7秒を維持し、過去の9秒版設定を流用しないこと、④今回の比較対象が採用済みCandidate-B baseline `manual_mt_v1` ではなく凍結Phase 10-B候補（F）であり、強化要因をOrdering単独と断定しないことである。正式評価済みの探索構成・評価関数・時間条件は変更していない。

## 2. 事前登録と原証拠の監査

- 事前登録設定: `benchmark_sets/submission_candidate_c/20261217-01.json`、SHA-256 `67e5568048fa998d872038e3f408e46f1ce75be276aa3600fb75146d76c038d8`。
- 登録JSON: `evaluation_results/submission-c/20261217-01/registration.json`、SHA-256 `9ba9f821b059b9f6ed78cfb5c3c8682fc52591468cae9dc489a81da2720e8ba9`。設定ハッシュ一致を確認した。
- 評価対象コード: `c701f0ccff73439ab5e9f3aebd0ab333bb9d2aee` をtarget commit、実行時HEADは `58653c6de4bc5ecc7ebb673154089a37feaa312b`。登録済み27ファイルの実バイトハッシュが一致した。
- 凍結比較対象B: `frozen-submission-phase10b`（Phase 10-B凍結ZIP）で、ZIP SHA-256は `5f7ab8381d5782149bb2a38e94c10043cc8f7336f00f134c46813b8ca4146196`。全memberハッシュ一致。**採用済みCandidate-B（`manual_mt_v1`）とは別物**である。
- 序盤・seed・schedule: 独立母集団502件から50件を選択。選択順、ペア内先後交換、登録済み開局、seed、case_idが全ペアで一致した。
- Coverage: 50/50ペア、100/100局が完了。全ペア `eligible_final`、attempt 1のみ、再試行0、実エラー0。
- 検証軸: schema 5、protocol、budget、complete checksums、全必須検証軸がverified。安全性違反0。
- 環境: 全50ペアでAC接続・saver off。`cpu_unstable` は37ペアで記録されたが、Candidate-C CLIと解析は既存方針に従い補助診断として扱い、適格外判定・ペア除外には使っていない。
- canary: 55行（reference 3、pair 52）。pair 02のattempt 1でCPU基準比超過（`cpu_slow_relative`）が1件、30秒待機後のattempt 2で通過。これはcanary内部の再試行であり、ペア再試行ではない。起動最大0.7363095秒、CPU中央値最大0.0254774秒。
- 集計再現性: `verify-analysis` は `verified=true`。保存集計 `analysis.json` のSHA-256は `959f1d285cafe8cb1f18e9bd94f8203252d1b70daae34f0b364df63aad2e0891`、`analysis.md` は `7cd267b423e2bfc48a4f5d9bc2c115148df630b242fbd9590153e8c6e3a1f24`。独立再集計でも点推定・区間が完全一致した。

### CPU変動診断の分布

全50ペアの前後中央値対称比（cpu_ratio）は最小1.00093、中央値1.30399、平均1.41084、p95 2.0707、最大2.34028だった。閾値は `tools/experiment_environment.py` の `CPU_RATIO=1.20`。37ペアが超過し、13ペアは非超過。他blockerはなく、全ペアでAC・saver off、停止なし、応答7秒超過0である。事前登録文書に `cpu_unstable` を診断扱いとする明示記述は確認できなかったが、Candidate-C CLIの判定とCandidate-Bで確立した補助診断方針に整合する。この扱いを記録する。

## 3. 成績と探索性能

| 指標 | 結果 |
|---|---:|
| 勝敗 | 84勝13敗3分 |
| 勝点率 | 85.5%（95% CI 79.5–91.5%） |
| 平均石差 | +20.66石（95% CI +17.31–+23.89） |
| 黒番 | 44勝4敗2分 |
| 白番 | 40勝9敗1分 |
| ペア勝点分布 | 1.00が34、0.75が3、0.50が13 |
| ペア石差 | 最小−13、中央値20.5、最大+41 |
| 終局石差 | 最小−44、中央値+20、最大+64 |

区間は登録seedによる20,000回のペア単位percentile bootstrap。時間優先探索であり、同一ノード数・同一CPU時間の比較ではない。

### 探索統計（A側normal_move 2,452件）

- 停止理由: `time_limit` 1,511、`terminal_depth_completed` 676、`new_depth_deadline` 265。全体では `no_legal_move` 107を含む。
- 完了深度分布: 8が781、7が484、9が384、10が200、11が136、12が90、5が57、6が56、4が50、2が54、1が77、3が54、13が25、14が4。
- 探索時間: 中央値6.17507秒、p95 6.17514秒、最大6.1771054秒、6.5秒超過0。
- 外部genmove秒（2,459件）: 中央値6.17554秒、p95 6.17590秒、p99 6.17608秒、最大6.1778294秒、7秒超過0。
- ノード数: 中央値255,798、平均199,862、最大389,071、総計490,062,240。
- 葉: 総計316,295,060。カットオフ: 総計116,857,758（ノード比23.85%、移動中央値22.42%）。
- NPS: 中央値44,635、平均45,246、最大70,838。
- 完全読み到達: `terminal_depth_completed` 676件のうち、完了深度と空き数が一致したものは673件。全676件を完全読み完了として集計し、空き数一致は673件と区別する。

Ordering処理時間の独立計測値は正式評価traceにないため、Ordering費用はOrdering-2の同一局面測定値を参照する。正式評価の開局を追加実験・最適化に利用していない。

## 4. 比較対象と技術的変更

### 正式比較対象B（Phase 10-B凍結ZIP）との差異

| 項目 | 凍結B（Phase 10-B） | Candidate-C |
|---|---|---|
| 評価関数 | Manual-mobility（旧構成） | Manual-mobility W0 `(100,32,5,-6,25,-35,-12,0)`＋Ordering用補助特徴 |
| 盤面 | 旧Bitboard | 高速化Bitboard（`legal_moves_from_mask`抽出と重用） |
| 探索 | 固定最大深度6＋6.5秒 | 時間優先反復深化（最大深度は空きマス数）＋6.5秒 |
| Ordering | 静的 | `adap-d3-ekh-m1` |
| TT | 無効 | 無効 |
| 終盤 | 深度6 | 終盤完全読みを含む時間探索 |
| 時間制御 | submission_configによる固定D6 | response_config 7秒目標、内部6.5秒、停止余裕0.5秒、新深度余裕1.0秒 |
| プロトコル | 変更なし | 変更なし（`ai_engine.py`、`response_config.json`はバイト一致） |

ファイル差は `ai_engine.py` 同一、`response_config.json` 同一、`bitboard.py` 71追加41削除、`manual_evaluation.py` 119追加2削除、`reversi.py` 121追加35削除、`search_trace.py` 15追加3削除、`timed_search.py` 603追加66削除（凍結BからC）。したがって、今回の勝利をOrdering単独の因果効果と断定しない。

### 採用済みCandidate-B baseline（`manual_mt_v1`）との差異

`ai_engine.py` と `response_config.json` はバイト一致。Manual W0の既存重み・評価式は維持され、`manual_evaluation.py` にはOrdering用の `opponent_potential_mobility` と `light_ordering_score` が追加された。`bitboard.py` は合法手抽出の抽出・重用（11追加7削除）。`timed_search.py` にOrdering機構と `adap-d3-ekh-m1` 設定が追加された。`reversi.py` は研究設定の接続と既定プロファイルが異なる。

`adap-d3-ekh-m1` は、着手後盤面の相手合法手数最小化（`board_metric='m1'`）、Killer・History、先行Killer（`eager_killer=True`）、残り深度3以上で盤面指標を適用（`min_remaining=3`）、ルート再並べ替え（`reorders_root=True`）、ルート・内部適用、TT無効を組み合わせる。

### Ordering研究の経緯

Ordering-1でRoot PV、PV Line、Root Rank、Killer、Historyを個別検証し、Ordering-2でM1〜M6盤面情報、Killer・History統合、Eager Killer、Adaptive Orderingを開発72局面で比較した。Ordering-2は `adap-int-ekh-m1` と `adap-d3-ekh-m1` を有力候補に選び、Ordering-3 R1で開発実対局を行ったが、5ペア開始時のAC条件逸脱があるため開発スクリーニングに留めた。そこで `adap-d3-ekh-m1` を正式候補として今回の独立評価を実施した。

## 5. 提出互換性・時間・メモリ

- ZIPは実行必要ファイル7件のみ（`ai_engine.py`、`bitboard.py`、`manual_evaluation.py`、`response_config.json`、`reversi.py`、`search_trace.py`、`timed_search.py`）。`web.py`、GUI、harness、テスト、docs、manifest、cache、過去ログは含まない。
- 起動方法はZIP直下の `reversi.py`。外部ライブラリ依存なし。
- Python 3.7.9の文法解析（py_compile）と、隔離したCPython 3.7.9埋込み環境での実行を確認した。CPython 3.13.5でも確認した。
- 独立展開し、環境変数 `REVERSI_*` と `PYTHONPATH` を除いたclean環境で、`name`、`ask`、`play`、`genmove`、`showboard`、`result`、`quit` を確認。独立refereeで着手合法性・盤面一致・終了コード0・stderr空を確認した。
- 応答時間: CPython 3.13.5で起動0.100秒・genmove 6.1756秒、CPython 3.7.9で起動0.089秒・genmove 5.9744秒。通常コマンド最大は1.7ms程度。いずれも7秒未満。
- 実行時ピークメモリ（開発専用単一局面の別検証、Windows PeakWorkingSetSize）: CPython 3.13.5が約23.37MB、CPython 3.7.9が約19.12MB。**正式独立評価中の実測値ではない**。
- 凍結ZIPと正式評価済みソースの関係: 7件中6件はバイト一致。`reversi.py` のみ、明示設定のない単体起動時に `move_ordering` を `static` から `adap-d3-ekh-m1` へ切り替える1行とコメントの変更である。探索アルゴリズム、評価重み、Ordering実装、時間条件、response_configは変更していない。正式評価は `REVERSI_EVAL_CONFIG` で同じ設定を明示していたため、単体起動でも同じ評価済み構成を選ぶための提出専用差分である。
- 大学提出サーバー実機でのPythonバージョン・起動方法・時間・メモリは未確認。アップロードは実施していない。

### 過去の9秒・9.5秒設定との対応

過去に提出ブランチ `fix/server-python-compatibility` で作成された `ranger-candidate-b-manual-mt-9s-20261216.zip` は、Candidate-B（Manual MT、Static Ordering）の応答目標を9.5秒へ変えた別artifactである。設定は `target_ns=9,500,000,000`、内部上限 `9,473,684,210ns`、停止余裕0.5秒、新深度余裕1.0秒、停止期限9.0秒、新深度開始約7.579秒、外部genmove期限10秒であり、Ordering研究の変更を含まない。正式な棋力評価は行われていない。

現在のCandidate-C凍結候補は、正式独立評価済みの**内部上限6.5秒・応答目標7秒**を維持しており、9秒版の定数・response_configを流用していない。過去9秒版は対応関係の記録に留め、設定変更を行っていない。

## 6. 凍結ZIP・manifest

- ブランチ: `submission/candidate-c-freeze`
- 提出用ソースcommit: `2a891a8a3fd01d83fedf57ef875ff5fe01446152`
- 成果物commit: `e78927e0616b745d99a409fca393aa665033aa9b`
- ZIP: `submissions/candidate-c/ranger-candidate-c-adap-d3-ekh-m1-20261218-2a891a8.zip`
- ZIPサイズ: 35,966 bytes
- ZIP SHA-256: `0e0ac3ce5604684b50ca7b0dbfc5b82575e36c1a80a72c844f95593349c48d91`
- manifest: `submissions/candidate-c/ranger-candidate-c-adap-d3-ekh-m1-20261218-2a891a8.manifest.json`
- manifest SHA-256: `3c37736d10f40be7c91086f595125c37d448bbc15e342d4d9e3268962a28e59c`
- 評価済みソースcommit: `58653c6de4bc5ecc7ebb673154089a37feaa312b`、target commit `c701f0ccff73439ab5e9f3aebd0ab333bb9d2aee`
- ZIP member SHA-256: manifestに7件を記録。`ai_engine.py` `7183233c...`、`bitboard.py` `5c18c194...`、`manual_evaluation.py` `26e77140...`、`response_config.json` `092b2c88...`、`reversi.py` `e075bf4a...`、`search_trace.py` `4ca99029...`、`timed_search.py` `880a81dd...`。
- 管理manifest（main）: `baselines/adap_d3_ekh_m1_v1/manifest.json`。状態は採用候補凍結であり、正式採用済みbaselineではない。

既存Candidate-BのZIP・manifest・baselineは変更・削除していない。

## 7. 原証拠アーカイブ

- アーカイブ: `evaluation_results/submission-c/20261217-01-evidence.tar.gz`
- サイズ: 9,149,261 bytes
- SHA-256: `859d8ad2da6d13559579373feee4facf256bdfc0a404512848582cf084b032a0`
- ファイル数: 1,082
- アーカイブ記録JSON: `evaluation_results/submission-c/20261217-01-evidence-archive.json`、SHA-256 `93ab2e1b9c08205a156e64abadb65e622360a9c0a8a41b7be8532c0540e1b30d`
- `inventory` → `verify-inventory`（1,081件、verified=true）→ `archive` → `verify-archive`（1,082件、verified=true）を実行し、全ファイルサイズ・SHA-256を照合した。
- 独立再集計結果は `evaluation_results/submission-c/20261217-01-final-review/final_verification.json`（SHA-256 `913e66dcc313242f59b233ecd796b1214c35b86a75e375acf80fe35a121c89e0`）、smoke結果は同ディレクトリ `smoke/smoke_result.json`（SHA-256 `532f5cbd50e101cd0ae8e3b93a43142b024d425674f42faf05bf1859af6236fe`）に保存した。

原証拠本体・非公開研究資産はローカルに保全し、GitHubへ公開していない。公開する文書にはhash・パス・集計値だけを記録する。

## 8. 品質検証・Git状態

- 正式登録時のResearch Full証拠: `evaluation_results/quality-bdd7e2dc05f240728573cb533b0f8d4f/quality.json`、`passed=true`、`scope=research-full`。変更前のmainソースとの一致を `plan` で確認した。
- 提出用ブランチの対象テスト: `tests/test_search_depth_research.py` の通常起動既定テストと独立Minimax照合テスト、7件成功。
- 本レビュー後の最終Quality Full: CPython 3.13.5（`C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe`）で `python -B tools/quality.py` を実行し、`evaluation_results/quality-30bb10f9def14e7f850a1e5f409fc53f/quality.json` に保存した。`passed=true`、`scope=full`、全11工程（environment・model・typing_scope・dependencies・lint・format・typing・pytest・smoke・snapshot・evidence）が成功した。pytestは2,569件成功（893.46秒）、合計所要979.1秒、終了コード0だった。
- コミット: 提出用ブランチ `submission/candidate-c-freeze` にソース差分と凍結成果物を日本語メッセージでコミットした。mainには本報告書・関連文書・baseline manifestをコミットする。pushは実施していない。

## 9. 残存課題

1. 大学提出サーバー実機でのPython互換性・起動時間・メモリ・最悪局面の応答時間は未確認。
2. CPU変動診断が37/50ペアで発生しており、環境差が棋力・時間へ与えた影響は定量化できない。正式評価の範囲では全ペアの応答・合法性・時間予算は検証済み。
3. 正式比較対象はPhase 10-B凍結ZIPであり、採用済み `manual_mt_v1` との直接比較ではない。Ordering以外の差分を含むため、勝利の要因分解は未実施。
4. 過去の9秒版は正式評価されておらず、今回の凍結候補にも適用していない。時間予算拡張を検討する場合は別候補・別事前登録・再評価が必要。
5. 提出用ソースは単体起動既定を評価済み設定へ合わせる1行差分を持つ。評価済みアルゴリズム・時間条件は不変だが、この差分を正式評価ソースとバイト単位で同一と扱うことはできない。

## 10. 今後の研究ロードマップ

1. 高速探索（探索プロファイリング、Alpha-Beta・PVS・Aspiration Window等）
2. Transposition Table（参照深度制限、Hash Move、表寿命）
3. 終盤完全読みの最適化（少空き専用処理、WDL Solver、Parity等）
4. 実戦棋譜分析ハーネス（Game Replay & Failure Analysis）
5. 評価関数の機械学習による強化（Manual特徴量、Ridge、GBDT、NN等）

今回は後続研究の実装に着手していない。凍結Candidate-Cは、正式採用判断後に高速探索・TT研究の比較基準として利用できる。

## 11. AGENTS.md

- 絶対パス: `/c/School/2026/後期/00_授業資料/情報学演習Ｂ/AGENTS.md`（Windows表記 `C:\School\2026\後期\00_授業資料\情報学演習Ｂ\AGENTS.md`）
- SHA-256: `1414cd0aca7f796d424dfba64329fb1486de761cb91f372591054ab90ea82fc3`
- 遵守状況: 全文を読み、日本語報告、最上位方針、原証拠・固定baseline保全、品質ゲート、Git運用（pushなし）、docs直下文書のyomiyasu手順に従った。正式評価済み構成の変更、ペア除外、統計条件変更、提出サーバーへのアップロードは行っていない。
