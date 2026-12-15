# Game Qualityの標準参照と運用

標準profileは `gq-w0-d4` v1。Manual W0を使い、各合法手を独立した全窓で固定D4まで探索する。D8参照最善手との実着手一致はD2の52.78%に対してD4が77.78%、最善評価値の相関は0.921と0.972、着手評価値の平均絶対差は0.02098と0.01378。参照も同じW0による推定値である。D2は軽量、D6・D8と6空き以下の独立照合付き完全読みは事後の任意解析とする。[Search Quality最終分析](search_quality_final_analysis.md)

通常の `harness.evaluate` は既存の評価・証拠保存の完了後にGQ-1を呼び出す。CLIの `--game-quality gq0` またはAPIの `game_quality=False` で原証拠保存だけにできる。Smokeでは既定がGQ-0。対局単位で外部環境を監視する既存キャンペーンは、取得終了後に保存済み評価報告を事後解析できる。補助結果の失敗は評価の正式な得点・統計・資格・終了コードから分離する。

保存済み開発棋譜の96個のW0評価値について、絶対値の50・80・95パーセンタイルは0.138・0.1744・0.203だった。初期閾値を丸めて±0.14、±0.17、±0.20に固定した。絶対値の閾値を含む側を強い分類に置き、符号で優劣を決める。2局の標本に基づく暫定分類で、勝率へは校正していない。形勢値は黒視点、Regretは着手側視点。終局ボーナスや欠測値を形勢の連続値へ混ぜない。

優勢・劣勢は絶対値0.17以上が2局面続いて成立する。同じ側の優勢継続中はイベントを重複させず、互角を経由した逆転も発生手と確認手を分けて保存する。未解析・別尺度の区間で連続性を切る。W0単位でRegret 0.05以上を重大ミス、根の最大値と最小値の差0.05以上を重大な選択とする。安全手は最善との差が0.05未満。完全読みで照合したWDL損失は即時に記録する。

着手集計は全着手と複数の合法手がある局面を区別し、評価済み件数・欠損と尺度を保存する。重大ミスの分母はW0尺度の評価済み着手、最善手一致は全合法手を評価できた着手。Missed WinとMissed Drawの分母は、独立照合済みで着手時にそれぞれ勝利・引分を保証できた着手。各対局の優勢・劣勢到達、維持・回復、逆転、占有率を集計し、AI・色・相手・段階の着手集計を保存する。

## 実測

保存済み2局の全108着手をD4で解析した。先行の単独実行は約4.76秒、品質Fullと並行した最終確認は約13.61秒。単独実行を単純換算すると100局あたり約238秒、12局面の平均32.54msからの換算は100局×60局面で約195秒。いずれも少数棋譜に基づき、入出力・他プロセス負荷・合法手数により変わる。再開では完了済み対局のファイルハッシュを保った。開発由来を照合したこの入力から候補39件を出力し、独立または由来不明の解析結果はexportを拒否した。

同一seedの短いSmokeをGQ-1とGQ-0で各2局実行した。勝敗、終局盤面、正式評価の状態が一致し、GQ-1だけに補助出力が作成された。保存済み開発棋譜の検証用profile SHA-256は `b814087a77dcfb147d7b8a04c3228103d007951c9f1cbfbae26e85a0a24b3e74`、元報告は `62a0a1e96f6bb0f27d73a21560d9a6afbffc26ec733062e8e19de9fc42c4c398`。

CPython 3.13.5の品質Full `quality-c77d350c37f842788873c62bc2d9e49f` は全11工程を通過。全pytestは2,274件、独立Smokeは1件。結果JSONのSHA-256は `3c49c3eed3050a4d562e595aa49629f8b70b82bb607cbf43fce3166f620f5436`。

## 操作

リポジトリのルートで、直接CPython 3.13.5を使う。自動解析の出力は各runの `game_quality/`。手動の再解析は、使っていない出力先を指定して開始する。

```powershell
$gqPy = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
$gqSource = 'evaluation_results/runs/001cf8b4b157420baeccf97e85b420cb/run-state.json'
$gqOut = 'evaluation_results/game-quality/local-d4'
& $gqPy -B -m tools.game_quality analyze --source $gqSource --output $gqOut
& $gqPy -B -m tools.game_quality status --output $gqOut
& $gqPy -B -m tools.game_quality resume --source $gqSource --output $gqOut
& $gqPy -B -m tools.game_quality summary --output $gqOut
& $gqPy -B -m tools.game_quality export --output $gqOut --destination "$gqOut/candidates.jsonl" --protected-population 'benchmark_sets/phase0/held_out.json'
```

別の保護集合も `--protected-population` で追加する。exportは評価報告と同じディレクトリにある母集合のハッシュ・用途・開始棋譜を照合し、開発用と確認できた対局だけを扱う。特徴量は着手前の盤面・手番・合法手。終局結果はラベル側に置く。詳細解析は別出力先で `--depth 6` や `--depth 8 --exact` を指定する。Profileには参照ソースのハッシュを保存し、再開時には元棋譜とprofileのハッシュを照合する。
