# Search Quality準備状況

2026-12-15に、局面ベンチマークの参照値生成とManual MTの探索品質評価を一つのSearch Quality campaignにまとめた。実験IDは `search-quality-20261215-01`。登録は `benchmark_sets/search_quality/20261215-01/` にある。本番campaignは未開始。

## 基準構成

比較対象は `baselines/manual_mt_v1/manifest.json` の凍結資産である。高速化済みBitboard、Manual固定係数W0 `(100, 32, 5, -6, 25, -35, -12, 0)`、Alpha-Beta、時間優先型反復深化、Static Move Ordering、TT無効を維持する。時間別測定は0.5秒、2秒、6.5秒で各2反復を独立実行する。Candidate-Bのheld-out序盤と旧Fの資産は変更・再利用しない。

## 実装した診断部品

`tools/search_quality.py` に、全合法手を個別rootとして固定深度探索する処理、時間予算別のMT探索、独立refereeで盤面更新する終盤完全読み、Best Move Accuracy・Top-k Hit/Recall・Regret・WDL Lossの基礎集計を追加した。D8は固定W0に基づく推定値とし、終盤完全読みの確定石差とは別尺度として扱う。

`reversi_player/timed_search.py` に、要求時だけroot着手別の深度・時間・node/leaf数・値・Alpha-Beta boundを取得する診断traceを追加した。通常の探索呼出しはtraceを渡さないため、採用構成の設定・返却値は変えない。

## 局面監査の入力復旧

授業用フォルダを基準に、Phase 10-Bの独立序盤50ファイルを `evaluation_results/ag/evaluation_results/b10/io/`、Phase 10-Cの独立序盤50ファイルを `evaluation_results/ag/evaluation_results/c10/i0/` で確認した。Phase 6.5の凍結testは `evaluation_results/phase6-5-supervised-20261118/dataset-final/test.jsonl` にある。凍結testの10,241棋譜とSHA-256は登録記録に一致した。

`tools.phase11_data._protected` を元の保存先に対して実行した。入力102件のSHA-256と件数、D4正規化後の558,088キーがPhase 11の保存済みmanifestに一致した。Phase 6.5およびPhase 11のtrain・validation・testと、Phase 11の過去学習監査で参照したPhase 7の棋譜も既存のハッシュと照合した。照合結果はmain worktreeの `evaluation_results/search-quality/recovery-20261215/historical-inputs.json` に保存した。SHA-256は `c470a16883b88b16e84a355b25c0c80e1ac5732ece11557966b57a28bcc64ceb`。

登録は開発用72局面（序盤・中盤48、終盤24）と独立検証用24局面（序盤・中盤16、終盤8）。各局面は別の乱数seedの合法棋譜から取り出した。序盤・中盤は44・36・28・20空き、終盤は6・2空き。元の生成案には終盤を10・6空きとする記述があったが、配置数と盤上の石数には初期4石分の差がある。既存の局面を維持して実際の空き数を記録した。

`audit.json` に、保存済みの対局序盤・ベンチマーク・orbit台帳と教師データに対するD4照合の対象ファイル、ハッシュ、件数を記録した。162,193件の過去の盤面・orbit記録、再生した教師棋譜1,908,461件、分割済み教師盤面100,000件との重複は0件。開発と独立の間で、手番とD4をそろえた盤面の最小差は11マス。配布済み台帳を利用した研究は、保存されている局面またはorbit IDの範囲を対象とした。教師棋譜の件数は記録数で、同じ棋譜を含む別ファイルをまたいだユニーク数ではない。

前の作業で初期CLIを試した際、登録済み開発集合の1終盤局面を使った履歴がある。その試行は個別のローカル出力に保存され、独立集合を使った成績や今回の時間見積もりには含めていない。今回のSmokeは登録96局面とD4非重複の別局面で実施した。

## 検証状況

採用済み `manual_mt_v1` の13資産は凍結manifestのSHA-256と一致した。前回Fullのformat失敗は3ファイルの整形漏れだったため修正した。CPython 3.13.5で新規回帰4件、lint、format、mypy strictが通過し、前回異常終了したWindows子プロセスの16ケースを含む関連テスト53件も通過した。2026-12-15の品質Full `quality-b2b4158c504d4e3ca02c447ca323d4cb` は全pytestを878.28秒、独立smokeを8.38秒で実行し、全段階PASSした。再実行時は子プロセス異常終了が再発しなかった。前回異常終了の原因そのものは特定していない。

最終版はCPython 3.13.5でSearch Qualityの回帰6件に通過した。品質Full `quality-fdb3d45121594828bcb330eaf252c78a` は全11工程PASS。全pytestは2,270件（729.91秒）、独立Smokeは1件（4.09秒）。結果ファイル `quality.json` のSHA-256は `fa64ec893e885f9ff51abab90b7fa9d2c51043253277782ed1119c6c7cd044c2`。直前の実行は、合法手のない終盤でパス後の最終石差まで照合する修正が必要と分かり、途中で停止した。

## 測定と分析

固定深度参照は各合法手を独立した全窓で探索し、完了した値を保存する。中盤D8の値が全手分そろったときだけD8基準のRegretを計算する。終盤は配列refereeによる完全読みと、BitboardおよびAlpha-Betaを使う別の実装で全着手の石差を照合する。制限は固定深度参照が1局面累計90秒・1根着手最大9.5秒、終盤完全読みが45秒・最大150万ノード、Bitboard照合が15秒。未完了と独立照合未確認は原証拠に残す。

開発局面では全合法手を対象とする1回の反復深化からD1〜D8の各完了結果を取得し、時間別は0.5・2・6.5秒の順番を局面seedで分散して各2回実行する。6.5秒は採用済み設定、短時間は既存の時間予算指定を使う。根着手の順序、探索窓の境界、反復完了は診断として保存する。計測はプロセス内探索に対するもので、提出プロトコルの通信時間を含まない。

Hidden BestはD2とD4それぞれで参照最善手に4位以下の手があるとし、すべて上位3手に入らない場合を強い見落としとする。Rank UnstableはD2とD6の順位の相関が0.5以下の局面。Criticalは確定石差のWDLが着手で悪化する局面。Exactは全根着手の確定石差が独立実装と一致した局面。順位は同値を同順位とし、Top-kの境界にある同順位の手をすべて含める。順位が全合法手分そろわない場合はTop-kを欠測とする。Regretは確定石差とD8推定値ごとに集計し、時間別の平均は各局面内で反復を平均してから求める。

## Smokeと本番時間の見積もり

登録96局面とD4非重複の6局面で、序盤・中盤の1局面あたり26.31〜105.01秒、終盤で0.004〜0.092秒を測った。中盤1局面ではD8が11合法手中7手まで完了した。終盤2局面は独立完全読みと一致した。計測用の6局面を各層の件数で重み付けすると、参照値生成と固定深度診断が約57分、時間別診断が約14分、合計で約71分。環境確認と局面間の探索量の差を見込み、75〜95分を予定する。6局面からの見積もりなので、停止や再開がある場合や、参照探索に時間がかかる局面が多い場合は延びる。

実際のWindows環境監視を使った別の2局面campaignは、1件完了時に停止し、再開後に2件を完了した。全手順は22.07秒。完了済み証拠のハッシュと更新時刻は維持され、開発分析には開発側の1局面だけが出力された。回帰テストでは独立側を意図的に読み取れなくしても開発分析が再現できることを確認した。実測記録は `benchmark_sets/search_quality/20261215-01/smoke-verification.json`。

## 実行手順

PowerShellをmainの作業ツリーで開く。Pythonのインストール先が異なる環境では `$sqPython` を対応する直接CPython 3.13.5の実行ファイルへ変える。

```powershell
Set-Location -LiteralPath 'C:\School\2026\後期\00_授業資料\情報学演習Ｂ\evaluation_results\worktrees\main-integration'
$sqPython = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
$sqRegistration = 'benchmark_sets/search_quality/20261215-01'
$sqOutput = 'evaluation_results/search-quality/20261215-01'

& $sqPython -B -m tools.search_quality plan --registration $sqRegistration
& $sqPython -B -m tools.search_quality run --registration $sqRegistration --output $sqOutput
```

進捗確認と一時停止は別のPowerShellで行う。上の4行で作業フォルダと変数を設定した後、下の必要なコマンドを使う。`pause` は次の局面境界で止まり、`status` が `paused` を表示してから `resume` できる。

```powershell
& $sqPython -B -m tools.search_quality status --output $sqOutput
& $sqPython -B -m tools.search_quality pause --output $sqOutput
& $sqPython -B -m tools.search_quality resume --registration $sqRegistration --output $sqOutput
& $sqPython -B -m tools.search_quality analyze --output $sqOutput
```

出力先には `state.json` と局面ごとの完了証拠を保存する。開発用証拠と独立側の参照値・分類は別ディレクトリにある。分析結果は開発用証拠から再計算した `analysis.json`。CPU比1.20超過は記録し、電源状態の変化・スタンバイ・低残量で停止した局面は中断記録に残す。再開時は登録ハッシュと完了証拠を照合する。
