# Eval-2 着手時の資産監査

実験ID・比較条件は未登録であり、これは過去資産の読み取り調査である。モデルの学習・選定・強さの評価は行っていない。

## 起点と固定資産

- `research/eval-2` は `research/eval-1b` の `8e031a75e994f9f4a08d57a86d3253379521eeae` を起点に作成した。main `32ff352b03cb1a8ae6c2f0fc645b71ca466ba479` はその祖先である。
- 元worktreeと新worktreeの追跡対象559ファイルをSHA-256で比較した。13ファイルに実bytesの違いがあったため新worktree側のみを元のbytesに揃え、559件すべての一致を確認した。13ファイルは改行変換によりGitで変更表示される。既存資産を新しい変更としてコミットしない。
- ルートのAGENTS.mdのSHA-256は `e8c0e74ef8e51dec9527a47d725057ddbf3820e22f542aeb26fa9f1270263703`。指定Ponytailスキルは `9badd22a32e19cb884e46dfa8d3aae82bb81dfa5484105b8b4f0262df823a509` と一致し、liteを適用する。対象設定の検査、品質と実測は省略しない。
- 直接CPython 3.13.5で既存 `test_phase6_ntuple.py`、`test_phase6_ntuple_io.py`、`test_eval_1b.py`、`test_eval_1b_explore.py` の118件が成功した。これはFull品質ゲートではない。Eval-1の原証拠から直接CPython 3.14.11を `../eval-1/research_data/eval-1/py314/python.exe` に確認した。研究用抽出器のimport・初期盤面での4パターンと色交換の基本smokeは終了値0。実行ファイルSHA-256は `fc50e7da042c5afdf66de615ddeb8aeea12bbfe098edd81b82340dbd9d8d0da6`、対象抽出器は `5a657f3d6dfd94b45005a2ee5c0741c22ae2a447a0189dceae37e733a2861d8c`。スクリプト・ログ・終了値は `evaluation_results/eval-2-initial/python314-pattern-smoke*`。この基本smokeはPython 3.14での全テスト、時間・メモリ安全性、提出サーバーの検証ではない。

## 教師台帳

元の `research_data/eval-1b/dataset.sqlite3` をSQLiteの読み取り専用モードで照会した。SHA-256は `1d56ea5a8641318962d91e5a281abc834a55a8ed1fac12926c43fa7b3b57fb6a`。Eval-1Bの原証拠ZIPのSHA-256は `ff6e492adda88b50668e48a1208a400d5e5792b4ce54607427d447290da546ad` と照合した。ZIP内7,317ファイル全件の名前・サイズ・SHA-256をinventoryと再照合し、不一致0、実終了値0、入力の前後hash一致を確認した。結果JSONのSHA-256は `4cc9a9b95ae266c656ef093d4f04b909b4e691edda568d4b6b20a7d92f0cc5e0`。条件とログは `eval_2_inventory_audit_protocol.md` と `evaluation_results/eval-2-initial/eval1b-inventory-verify*`。

局面プールはtrain 439,712・validation 54,780・test 50,851局面、対局数はそれぞれ25,975・3,235・3,004。同じ対局の分割またぎは0件。level 5の保存済み候補手はtrain 101,069局面・874,592行、validation 2,227局面・19,388行、level 9はvalidation 512局面・4,460行。両levelを持つ局面は各levelに計上する。

level 5のtrainを盤面の2つの64-bitマスクのpopcount合計で層化した。占有4〜31石は31,404局面（偶数15,555、奇数15,849）、32〜47石は35,843局面（偶数17,776、奇数18,067）、48〜64石は33,822局面（偶数17,776、奇数16,046）。この層の境界は監査用であり、実験の事前登録ではない。

教師付き局面とlevelの組103,808件について、rankが0から連続しないもの、同一局面・level内で候補手が重複するもの、値が[-64,64]を外れるもの、両マスクが重なるものはいずれも0件。rank 0の値は同一局面・levelの最大値と全件一致した。level 5では候補手が1つの局面が3,869件、先頭2手が同値の局面が15,867件あった。追補の事前記録に従い、既存BitPositionの合法手と教師候補手を103,808組で全件照合した。不一致0、実終了値0、実時間25.34秒、監査前後の台帳hashは一致した。結果JSONのSHA-256は `368293e8962b4701e4166695ed901f095a0880dfb467a42a833dba02d1522935`。条件と実行証拠は `eval_2_teacher_audit_protocol.md` と `evaluation_results/eval-2-initial/teacher-legal-audit*` にある。これは独立oracleでも教師値の正解検証でもない。盤面は手番基準に正規化されているため、この集計だけでは元の黒番・白番の分布を確認できない。

旧testは学習に使用しない。Eval-1B validationのモデル選定や探索に使用した対局を新しい独立testとみなさない。新しいtest・探索集合は既存の全学習・選定・回帰・正式独立評価資産との対局単位、D4・色交換単位の排除を先に登録・検証する。正式独立評価の開局・seed・結果を学習に利用しない。

## 既存実装の再利用候補

`reversi_player/ntuple.py` は2・3マス直線の3進index、8つのD4像を重複を含めて足す黒視点tanhモデル。`ntuple_bitboard.py` は同じ参照順のBitboard実装、`ntuple_io.py` は定義・重み・ハッシュの検証を担う。手番別重みと黒視点の既存契約は、Eval-2で検討する自分・相手視点の石差回帰と同じではない。既存モデルの意味や固定形式を変更せず、再現基準として保護する。

`tools/eval_1b.py` は独立worker、状態、pause/resume、教師バッチを持つ。Eval-2に必要なモデル学習、自動選定、未学習率、全Stage連携やPID再利用時の安全性が揃うと仮定しない。必要な機能と契約を読んで再利用箇所を決める。

## 研究資料の初期確認

- Lucas (2008), [Learning to Play Othello with N-Tuple Systems](https://repository.essex.ac.uk/3820/)：N-tupleによる局面価値とTD学習の原著。探索費用を含む提出環境での性能を保証しない。
- Buro, [LOGISTELLO – A Strong Learning Othello Program](https://skatgame.net/mburo/ps/log-overview.pdf)：対角線、辺+2X、隅2×5・3×3と13段階、線形回帰。約300万局面を用いた報告。本文の実装条件とRangerの費用差は実測する。
- [Egaroucid技術解説](https://www.egaroucid.nyanyan.dev/en/technology/explanation/)：パターン評価、追加特徴、60段階、Adamを説明する。記述が教師7.8.2の実装と完全一致するか未確認。
- [Edax 4.6リポジトリ](https://github.com/abulmo/edax-reversi)と[評価器ソース](https://github.com/abulmo/edax-reversi/blob/master/src/eval.c)：評価資産 `eval.dat` と評価器は別途確認する。重みの再配布条件と尺度は未確認。
- [BlueZebra公開元](https://bluelinegamestudios.com/posts/introducing-bluezebra-a-gpl-command-line-reversi-ai/)はWZebra由来のGPL版と説明する。Zebra原版の評価方式・バージョン別資産条件は未確認。
- [Egaroucid学習データ公開条件](https://www.egaroucid.nyanyan.dev/ja/technology/train-data/)は利用可否と再配布条件を元データごとに確認する。非公開・再配布不可資産はGitへ登録しない。

本調査は未完了。各実装のバージョン固定、色交換・対称性・段階・学習・圧縮・速度の確認、データの利用条件、蒸留原著の調査が残る。

## 既存の分割と保護対局の追加確認

`exploration/population.json`（SHA-256 `eab0cfe524d5fd65997680ed9ee53ff5b18ca17cf8b73ba8bb61db7229950374`）にはGame Analysis回帰とD4同値な保護対局が1局記録されている。元台帳を読み取り専用で確認すると、この対局はtrainプールに18局面あり、そのうちlevel 5ラベル付きは3局面、train先頭100,000の範囲にも3局面含まれる。Eval-1B探索のclean-fitは対局単位で除外した。新たなtrain選定でも、この対局を3行だけでなく対局全体から排除する必要がある。これは保護対象全体を1局に限定する根拠ではない。正式評価資産や旧test、新規testとの分離は別途監査する。

既存 `tools/eval_1_train.py` のCLI `main()` はtrain・validation・testをすべて読み出して評価を計算する。Eval-2の学習・モデル選定でこのCLIをそのまま呼ぶと、testに触れるため、旧test非使用という要件を満たせない。既存の個別計算関数は契約を検証したうえで再利用し、学習・選定入口はtrain/validationだけを明示的に読む必要がある。testの閲覧や集計は独立test確定・モデル選定完了後の登録済み手順で別に行う。

`tools/eval_1_data.py` の教師生成は、局面を手番Xで与え、全合法手のhint値を保存し、盤面ごとにcacheを消去する。rank 0は親局面における推奨手の値として保存された行であり、同じ数値を子局面の手番視点の値として無条件に扱ってはならない。符号、パス、深度・探索設定・尺度の対応を確認してから候補手蒸留に使う。

追加照合では、保存済みGame Analysis回帰56局面について既存のD4・色交換キーを作り、Eval-1Bの `position` 全分割を読み取り専用で検索した。trainの `REG-0040` が1件、残る55件は該当なし、validation・testでの一致は0件。検査対象は台帳に採取された局面に限り、全棋譜の全局面との重複を保証しない。実終了値0、台帳は前後で同じhash。証拠は `evaluation_results/eval-2-initial/game-analysis-overlap.py.txt`（SHA-256 `00c7832755b618948991cb5b0fc8f8d23d2c51f507f9ade4eadbcacad4a1d32d`）、`game-analysis-overlap.json`（SHA-256 `965ba8f0c716f529a396f877e8ed1ad34d3a8da28313eb6998c96bd4ca0b272e`）、ログと終了値ファイル。

## D4・色交換キーの呼び出し前提

既存 `tools.eval_1b_data._key(a,b)` は、最初の順序付きペア `(a,b)` を内部でD4正規化せず、`canonical(b,a)` との辞書順最小を取る。したがって、この関数へ未正規化の盤面を直接渡してD4不変キーとして扱えない。既存 `_positions` と `tools.eval_1b_explore._population` は先に `canonical` を呼んでおり、今回の `game-analysis-overlap` も同じ順序である。

小さな確認として、独立refereeの初期盤面から `BitPosition` で黒・白とも先頭合法手を1回ずつ着手した6石局面を生成し、既存 `symmetries` の8像を比較した。`_key(a,b)` へ直接渡した場合は2種類、各像に `canonical(a,b)` を適用してから渡した場合は1種類だった。これは既存の上記呼出し結果が誤っているとの証拠ではない。新規の全局面漏洩検査では入力を正規化する入口を明示し、独立なD4・色交換変換と合法棋譜を含む回帰テストを追加する。既存関数の動作・旧原証拠は変更しない。

上の確認の実終了値は0。検査コードは `evaluation_results/eval-2-initial/d4-key-precondition.py.txt`（SHA-256 `cf73eb897f450dba1bc9ff682299652df8897b5cb7c1277f8d15aa6fdbddfc2b`）、結果JSONは `d4-key-precondition.json`（SHA-256 `8f02d243640a71560d204d1a66bf6a5a82a18181b7c7a496a372354ffd326bf8`）。ログと終了値も同じディレクトリに保存した。

## 教師候補手の順位と先頭2手の差

保存された隣接rankの値は、train level 5で773,523組、validation level 5で17,161組、validation level 9で3,948組を照合し、後のrankが前のrankより大きい逆転は0件だった。rank 0とrank 1の差を石差の単位で集計すると次のとおり。候補1手のみの局面には差を定義しない。level 9の512局面はlevel 5との比較コホートであり、両levelの件数を足して別局面数にしない。

| 分割・level | 局面数 | 1手のみ | 先頭2手同値 | 差1石 | 差2石以上 |
|---|---:|---:|---:|---:|---:|
| train・5 | 101,069 | 3,782 | 15,520 | 20,039 | 61,728 |
| validation・5 | 2,227 | 87 | 347 | 437 | 1,356 |
| validation・9 | 512 | 19 | 86 | 63 | 344 |

保存値の差であり、最善手の正しさや教師の確信度を保証しない。読み取り専用SQLと出力・終了値は `evaluation_results/eval-2-initial/teacher-rank-gap*`。SQLのSHA-256は `5d271136e61a6cf296438dd3f231e70821a229b3cf9684eea159e0553508bb7c`、出力ログは `90938004a94e3382344c91655bb4dde6d0edba2d9c46cbab83823d35e22468d2`、実終了値0。

## 途中段階の品質Full

直接CPython 3.13.5で現在のソースに対して品質Fullを実行し、実終了値0、pytest 2,791件成功、11必須工程の全成功を確認した。既存 `verify_quality_report` でpublicationと現行source hashを照合した。品質JSONのSHA-256は `39e22fa4879e7c1d9b6055b784357396ef23b73e0423f230aa804a70861edfa4`、原証拠は `evaluation_results/quality-1c2ef0678a9a4e88bc9bce2e2f50321b/`。これは途中段階の検証であり、以後sourceが変わる場合は最終sourceの品質Fullが別途必要。Research Full、棋力改善、提出サーバー実測を意味しない。
