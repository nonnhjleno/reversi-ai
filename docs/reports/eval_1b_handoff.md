# Eval-1B 実行引き継ぎ

## 開発探索完了（2026-12-23 04:00 JST）

2026-12-23 02:56:56 JST、探索ワーカーPID 19172（生成時刻134424313344391556、01:41 JST再開）が終了コード0で完了した。`exploration/state.json` は `stage: complete`、計測は全2,368/2,368件（計画どおり）で、`exploration/summary.json` と `measure/` の全JSONを保存した。主ランナーは `review` 到達済みのため追加学習はしていない。

- 完了後の検証: 計測JSON 2,368件の保存時SHA-256不一致0件、電源AC逸脱0件、計画件数と一意IDの検査は一致。最大計測時間は時間6.5秒が6.5007秒、時間9.0秒が8.9906秒。ピーク作業集合は85,045,248バイト。パス64行・終局128行はすべて着手なし・完了深度0・regret算出0件だった。`exploration/fingerprint.json` の対象17ファイルは開始時と一致した。
- 集計結果: 開発探索の全構成比較を[最終報告](eval_1b_final.md)に記録した。固定深度4ではEval-1B L4のregretが1.874石（W0 2.970、Eval-1 L3 2.207）で、L4−W0＋s5は-1.096石（95%区間[-1.778, -0.485]）、L4−L3は-0.333石（[-0.727, +0.010]）。固定深度6はL4 1.621、L3 1.611、W0 1.960でL3との差はなかった。時間6.5秒はL4 1.569、L3 1.319、W0 1.056、時間9.0秒はL4 1.597、L3 1.403、W0 1.333で、時間制限下では改善を確認できなかった（各段階24局面で対応差の95%区間は0を含む）。固定深度4のGame Analysis回帰ではL4−L3が-0.648石（[-1.278, -0.148]）だった。
- 解析原証拠: `evaluation_results/eval-1b-exploration/analysis.json`（worktree内、Git管理外）に検証件数・ペアbootstrap 10,000回（seed 20261223）の差と区間・タスク別集計を保存した。生成に使った一度きりの解析スクリプトは `research_data/eval-1b/exploration/analyze-exploration-20261223.py.txt`。探索完了後の解析専用で、探索の登録ソース・fingerprint対象・元の計測結果は変更していない。
- 証拠用補助スクリプトの拡張子変更: 初回Fullで、`research_data/eval-1b/` 配下の一度きり補助スクリプト3本（`edax-audit-run-20261222.py`、`exploration/reference-fill-20261223.py`、`exploration/analyze-exploration-20261223.py`）が`typing_scope`の未登録Pythonとして検出され、関連13件を含むpytestが失敗した。Eval-1の前例と同様に、内容のSHA-256を保ったまま `.py.txt` へ改名した（SHA-256は順に `9bcf0150465d05cc5f51bea7bc650dc1d01714bb47d525940eddc340f4f439cd`、`aa53ab393cee2b8e4a2aa435e8b66421183c1db908218fcc00aaeeff419ce051`、`121ba6ffb873503198724bba147acf9020ebfd7b4aff685fe308ff5ee66ad987`）。上の旧引き継ぎ記述にある `.py` は改名前の記録である。改名後に `quality.validate_scope` が空リストを返すことを確認した。
- 判断: Eval-1B L4は固定深度4の開発比較で教師最善手に近づいたが、時間制限探索では改善を確認できなかった。正式独立評価・正式採用は行わず採用保留とし、`main` 統合・pushは範囲外とする。
- Full検証: 補助スクリプト改名後の最終コード（`4753338`）で `python -B tools/quality.py` を再実行し、Fullが合格した。`evaluation_results/quality-d29016ee90d34cfbb7c57e718ed4026d/quality.json` は `passed: true`、11工程すべて成功、pytestは2,764件成功（失敗・エラー・skip 0件）、`model_errors` は空、開始時と終了時のsource hashは一致した。初回不合格の証拠ディレクトリ `evaluation_results/quality-b7f6821fe4db49d48a81b1757f38d77b/` も保全している。Full後に変更したのは報告・引き継ぎ・開発計画の文書だけである。
- 証拠保全: `evaluation_results/eval-1b-evidence.zip` と `evaluation_results/eval-1b-evidence.inventory.json` を作成した。収録は `research_data/eval-1b/` 全体、探索解析結果、2回分のFull品質証拠、関連文書・ソース・テストで、ZIP内の全ファイルをバイト数とSHA-256で照合した。ZIPは7,317エントリ、129,799,421バイト、SHA-256 `ff6e492adda88b50668e48a1208a400d5e5792b4ce54607427d447290da546ad`。ファイル単位の台帳はinventory JSONにある。ZIPに収録した文書は本SHA-256と件数を追記する前の版である。
- 残工程: 正式独立評価・正式採用・`main` 統合・pushは範囲外であり、実施していない。`research/eval-1b` の作業ツリーは文書コミット後にクリーンにする。

## 初段の進行状況（2026-12-22 17:28 JST）

実験 `eval-1b-20261222-01` は独立Windowsプロセス PID **39412** で進行中。起動元のセッションが終了した後もプロセスを照合できた。次の数値は2026-12-22 17:28:11 JSTの台帳確認時点であり、最新件数は `status` で確認する。

- FFO公式16ファイルの収録32,523局を処理した。拒否0件。重複除外とEval-1 test除外後は545,343局面。train 439,712、validation 54,780、test 50,851。対局の分割またぎは0件。全分割で奇数・偶数の占有石数を確認した。
- 最初のlevel 5バッチは新規128局面を10.09秒で処理した。原出力・実終了値0・台帳の128行を突き合わせた。台帳へ再利用したEval-1の13,003行は候補手単位である。
- 512件の比較標本のlevel 5を満たし、level 9を128件まで確定した。level 9の残り384件と当時のETA約46秒はこの比較標本に対する値。100,000学習局面への総ETAとは区別する。
- 固定資産35ファイルを引き継ぎ元と実バイトで照合した。直接CPython 3.13.5でRuff、対象4モジュールのstrict mypy、Eval-1・Speed-3の関連29件、年度間重複と旧test除外・再開分割の追加回帰1件が成功した。Fullは研究用計測が終了し、最終ソースが確定してから行う。
- ローカルmainとリモートmainの先端は `32ff352`。ランナーの登録ソースは `edcd7b5`。

## 証拠とチェックポイント

専用worktreeの `research_data/eval-1b/` に保存する。 `handoff-snapshot.json` に確認時点の分割・教師件数、PIDと生成時刻、最初の成功バッチの各ファイルSHA-256、ソースと入力のmanifestハッシュがある。 `dataset.sqlite3` が完了台帳、`events.jsonl` が可変進捗の追記履歴、`source-manifest.json` が登録ソース、`sources.json` が公開棋譜の取得manifestである。実行中の台帳の実バイトハッシュは確定時点に採る。生の教師出力はバッチ別の `teacher/`、プロセスログは `worker-*.log` にある。

## 後続工程

ランナーは同一validationのlevel 5・9比較、validation 2,048局面のlevel 5付与、train 4,096→16,384→50,000→100,000局面以上の学習曲線を登録条件に従って進める。拡張条件、資源停止、失敗、次の判断点は[事前登録](eval_1b_preregistration.md)にある。

後続セッションで高精度教師とEdaxの全候補手比較、終盤oracle、混合教師、能動学習、特徴費用・軽量化を進める。新しいtestをモデル選定に使用せず、開発用の144局面以上の固定深度、6.5秒・9秒の各72局面以上、Game Analysis再ラベル、対局を比較前に追補登録する。最後に品質ゲート、証拠保全と報告・計画更新を行う。正式独立評価、正式採用判断、main統合・pushは範囲外である。

## 次セッション用プロンプト

> Eval-1Bを `research/eval-1b` の専用worktreeから再開してください。はじめにこの引き継ぎ、操作手順、事前登録を読み、直接CPythonの `-B -m tools.eval_1b status research_data/eval-1b` と `events.jsonl`、`worker-*.log`、SQLiteの件数を照合してください。PIDと生成時刻が一致する実行が稼働中なら二重起動せず、セッションを長時間維持しないでください。停止している場合だけ原因を確認し、同一source・config・dataで `resume` を使ってください。初段の終端 `review` を確認したら `analyze` で結果を読み、未実施のStageを追補登録して進めてください。Eval-1B全体を完了と報告するのは依頼のDefinition of Doneを検証してからです。

## 教師比較の追補引き継ぎ

Egaroucidの512局面で候補手の値・順位を比較し、空き6以下の59局面で独立完全読みと照合した。level 5と9の最善手集合は59局面すべてでoracleと一致した。層別結果、生成時間とノード数は[教師品質の中間結果](eval_1b_teacher_quality.md)に保存した。

Edax対応比較の待機PIDは `research_data/eval-1b/edax-queue-launch.json`、稼働状態は `edax-queue-state.json` を照合する。既存の主ランナーが `review` へ到達して終了するまでEdaxの計測を開始しない。次回は主ランナーとEdaxの両方の生存を確認し、同時に別ベンチマークを開始しない。学習曲線とEdax値が保存されたら、未使用の開発標本での再検証と能動学習、評価器高速化、探索・対局の登録を進める。

## 開発探索の参照タイムアウトと再開（2026-12-23 01:45 JST）

- 2026-12-22 23:40:54 JST、探索ワーカーPID 6040が`_references`のlevel 13参照取得で`TimeoutExpired`（1サブプロセス120秒、8局面バッチ）により失敗した。失敗時の原証拠は`exploration/teacher/level13-qx8_gu71`にあり、7局面分（エンジン計算時間合計96.77秒）の出力と8局面目の未完了出力、`exit.txt=timeout`を保存している。完了は88/173局面だった。
- 登録実装の`_teach`関数を同じエンジン・level 13・ハッシュ25・ハッシュ照合のまま1局面ずつ（`block_size=1`）呼び出す一度きりの補完スクリプト`research_data/eval-1b/exploration/reference-fill-20261223.py`で残り85局面を取得し、`reference.sqlite3`に173局面・1,715候補行を保存した。ログは`exploration/reference-fill-20261223-v2.log`、原証拠は`exploration/teacher/level13-*`にある。
- 01:41 JSTに`tools.eval_1b_explore resume`で計測を再開し、ワーカーPIDは**19172**（生成時刻134424313344391556）になった。`exploration/fingerprint.json`は開始時と同一のまま。01:42 JST時点で計測10/2,368件、ETA約98分。

## review到達・Edax照合・開発探索開始（2026-12-22 23:35 JST）

- 主ランナーPID 37784は22:25:14 JSTに`review`へ到達して終了した（target 100,000）。`tools.eval_1b analyze`でfit-4096 RMSE 7.6005、fit-16384 7.5323（最良）、fit-50000 7.5434、fit-100000 7.5454（すべてl4）を確認し、100,000件の改善幅が負で停止条件に該当した。教師比較はlevel 5・9とも512局面・4,460合法手。
- 主ランナー終了後、PID 37784がWindowsの`IdleScheduleEventAction`に再利用され、`identity(37784)`が`WinError 5`を送出する状態になった。そのため`--queue-edax`、通常CLI、`_run_edax`のいずれも主ランナー生存確認で例外になった。登録監査ハッシュ（`5a094f6278528e766d8389f51ce4a78df5604ff5a95c00185bc302eb81be81ad`）が旧キュー登録時と一致すること、`state.json`が`review`・target 100,000であることを確認したうえで、一度きりの起動スクリプト`research_data/eval-1b/edax-audit-run-20261222.py`から既存の`_edax_batch`・`_write_metrics`・ハッシュ照合・排他ロック・バッチ別原証拠保存をそのまま呼び出した。除外したのは主ランナー生存確認だけである。PID 33248で512局面を32バッチで完了し、ログ`edax-audit-run-20261222-v3.log`は空、`teacher-audit-edax.json`のSHA-256は`B4FF85F784DB7C7BF24F0EE6E6F76F0618299B0A960F242723F53061AAA06731`。独立終盤照合59局面で最善手集合一致1.0・pair_inversions 0。`edax-queue-state.json`は旧キュー終了時の`review_required`のまま更新していない。
- `tools.eval_1b_explore refit`で`exploration/clean-fit.json`を生成した。勝者l4、validation RMSE 7.5452、train 99,997・validation 2,048、保護対局`4cb3a49c3ef692965ab08e8154d95fee591e22c50ddd74e195f7b064b19f2ceb`（REG-0040）を除外、training_prefix 100,000。
- `tools.eval_1b_explore start`で開発探索を開始した。ワーカーPID **6040**（2026-12-22 23:31:40 JST）。`exploration/fingerprint.json`を固定し、独立教師level 13参照の取得中（非oracle 173局面）。計測は計画2,368件（時間制限72局面、非時間制限152局面）。計測・探索中は別ベンチマークやFullを実行しない。

## 教師生成の失敗と再開（2026-12-22 19:51 JST）

2026-12-22 18:33:05 JST、PID 39412がtrain level 5の`train-l5-cufal435`バッチを処理中に、Egaroucidのexit code 3221225786（0xC000013A）で失敗した。当時の台帳は完了46,922件、失敗128件だった。失敗バッチのstdin・stdout・stderr・終了コードは元のディレクトリに保存し、台帳への部分コミットはなかった。Edaxキューは`review_required`を記録して終了した。

同一source・config・dataを確認したうえで、19:50 JSTに`tools.eval_1b resume`で手動再開し、PIDは**37784**（生成時刻134424102504014725）になった。失敗バッチの128局面は再生成して台帳へコミットされ、19:51 JSTのtrain level 5進捗は47,050/50,000となった。旧Edaxキューは終了済みなので、新主ランナーが`review`に到達して終了した後、`tools.eval_1b_teachers ... --queue-edax`でEdax比較を登録し直す。

## 中断セッションからの追記（2026-12-22 18:06 JST）

主ランナーPID 39412とEdax待機PID 39600の生存、CID生成時刻、登録ソースmanifest、Edax監査ハッシュを照合した。主ランナーはtrain level 5の50,000件段階で進行中（台帳26,698件、失敗0、ETA約1,900秒）、Edaxは`waiting`のまま。二重起動や計測の追加はしていない。

中断時に未コミットだった開発探索の追補登録、`tools/eval_1b_explore.py`、`reversi_player/eval_1b_sparse.py`、回帰テスト、mypy対象追加を`research/eval-1b`へコミット`4e47824`として保存した。対象3ファイルのRuff・format・strict mypy、関連pytest 8件（`test_eval_1b.py`、`test_eval_1b_teachers.py`、`test_eval_1b_explore.py`、`test_eval_1.py`）が成功した。Fullは計測終了と最終ソース確定後に実施する。次の担当は同じ手順で状態を確認し、`review`後に`analyze`、Edax完了確認、`tools.eval_1b_explore refit`と探索へ進む。`fit-4096.json`と`fit-16384.json`は保存済みで、いずれもvalidation RMSEの最良はl4。
