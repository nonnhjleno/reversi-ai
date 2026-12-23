# Eval-2 パターン評価と蒸留の資料調査（途中）

この資料は公開資料の設計と利用条件を確認した記録であり、外部コード・評価重みをRangerに取り込む許可や、Eval-2候補の棋力改善を示さない。オンラインのmasterや解説ページは更新されるため、資産を利用する前にコミット・取得日時・bytes hashと当該版の条件を確定する。

## Logistello

Buroの[概要資料](https://skatgame.net/mburo/ps/log-overview.pdf)の評価関数節では、4〜8マス対角線、盤内の水平・垂直線、辺と2つのX-square、隅2×5と3×3を、盤上の回転・反転した各出現についてテーブル参照して合計する。占有石数13〜16から61〜64までの13段階と、段階別の偶奇項を使う。著者は、約8万局に由来する約300万局面を棋譜木で伝播させた終局石差をラベルにして線形回帰したと述べる。開中盤のラベルは近似であり、最適値の保証ではない。

Rangerでの示唆は、辺・隅・直線の比較、学習と評価費用を段階別に測ること。Logistelloと同じパターン数・学習量・実行費用をPythonで前提にしない。論文中のアイデアを研究することと、実装・重みの利用を区別する。

## Edax

[Edax 4.6のeval.c](https://raw.githubusercontent.com/abulmo/edax-reversi/master/src/eval.c)の先頭にはversion 4.6の表記があるが、参照URLのmasterは可変でありコミット未固定。`EVAL_SIZE`、`EVAL_PACKED_SIZE`、`unpack`、`eval_set`、`eval_update`、`eval_pass` を確認した。3進indexを作り、パターン内の左右反転などの写像で格納する重みを共有し、色交換のindex表も生成する。着手・反転に伴うindexの差分更新と手番切替を実装し、パスでは手番を切り替える。Rangerで同じ差分方式を導入する場合は分岐・中断・復元の正確性とPythonでの実測が必要。

ソース上の定数は展開後重み226,315、段階61、パック済み114,364値/段階、int16。記載された確保式の計算上のサイズは55,221,348 bytes、パック値本体は13,952,408 bytesで、ファイルヘッダやその他のメモリは含めない。コード中の隅9マスのコメントは圧縮後1006とあるが、定数配列は10206であるため、実測やソース実行なしに前者を採用しない。[ライセンス文書](https://raw.githubusercontent.com/abulmo/edax-reversi/master/LICENSE)はGPL-3.0本文。外部の `eval.dat` の個別来歴・利用および再配布条件は未確認であり、コードのライセンスをそのまま重みの許諾とみなさない。

## Egaroucid

作者の[技術解説](https://www.egaroucid.nyanyan.dev/en/technology/explanation/)の評価関数節（2025-11-29更新と記載）は、盤面パターンを3進indexで参照し、追加特徴と合算、60段階、Adamによる学習を説明する。盤面パターン図は7.7.0の例、回転・反転後64特徴。辺と隅を多く含め、連続線をカバーする理由として合法手に関する情報を挙げる。作者は精度・評価費用・探索順序の相互作用とランダムメモリアクセスにも言及する。教師として使われた7.8.2の実装とこの解説の差異は未照合。

[公式リポジトリ](https://github.com/Nyanyan/Egaroucid)のコードはGPL-3.0-or-laterと明記される。[学習用棋譜の配布条件](https://www.egaroucid.nyanyan.dev/ja/technology/train-data/)と各データの版・再配布条件を利用前に個別確認する。外部データと生成教師・評価重みは別の資産であり、同一条件とは仮定しない。

## Zebra

WZebra由来の[BlueZebraの公開説明](https://bluelinegamestudios.com/posts/introducing-bluezebra-a-gpl-command-line-reversi-ai/)はGPL版と説明する。[公開されたZebraソースのeval.c](https://raw.githubusercontent.com/hoshir/zebra/master/eval.c)は評価制御と終局評価を扱い、このファイル自体には局面評価の知識がないと述べている。[patterns.c](https://github.com/hoshir/zebra/blob/master/patterns.c)は3のべきと鏡映テーブルを作り、行・列の3進indexと各マスに依存するパターンを保持する。[getcoeff.c](https://github.com/hoshir/zebra/blob/master/getcoeff.c)は辺+2X、内側の行・列、4〜8マス対角線、隅3×3・5×2の係数を扱い、鏡映写像を使って展開する。段階間係数は整数の重み付き平均で補間する。公開コピーのREADMEは原版コードを2014年4月に取り込んだと説明し、GPLと記載するが、元のcoeffs2.binの来歴・再配布条件と原版との差異は未確認。派生コピーのmasterは可変なので、資産を使う前に版を固定する。

## N-tupleと順位学習

Lucas (2008) [Learning to Play Othello with N-Tuple Systems](https://repository.essex.ac.uk/3820/)はN-tuple値関数と自己対戦TD学習を調べる。本文は主として1手読みの比較であり、探索あたり評価費用が深さへ及ぼす影響を著者自身が限界として挙げる。Eval-2では教師RMSEだけでなく6.5秒・9秒下の探索結果と費用を測る。

Rúnarsson・Lucas (2014) [Preference Learning for Move Prediction and Evaluation Function Approximation in Othello](https://repository.essex.ac.uk/9047/)は、ペアごとの選好学習、盤面反転などを比較する。公開論文はCC BY 3.0と記載される。研究は主に専門家棋譜と1手読みの比較であり、高精度探索教師を使うRangerで同じ優位性が出るとは限らない。同値手、教師の探索深度、子局面での手番・パス処理と尺度を検証したうえで回帰・順位・混合損失を事前登録し、validationのみで選ぶ。

Hinton・Vinyals・Dean (2015) [Distilling the Knowledge in a Neural Network](https://arxiv.org/abs/1503.02531)は教師出力から小さなモデルへ知識を移す考え方を示す。分類のsoft targetに関する手法を探索教師の石差と同一視せず、候補手値の校正と順位を別々に評価する。

## 残件

Zebra資産の条件と版の確定、EdaxとEgaroucid 7.8.2の版固定、ライセンスと再配布条件、教師尺度・色交換・探索設定の照合は未完了。資料で示された性能をRangerの実測値に転用しない。

## 追加データ候補の由来と分割上の制約

[Egaroucid公式学習データの配布説明](https://www.egaroucid.nyanyan.dev/ja/technology/train-data/)を確認した。2026-06-02公開の `v0002` は、初手から指定手数をランダムに打った後、Egaroucid 7.8.0 level 11とEdax 4.5.5 level 11が対局した棋譜で、開始条件8〜59手ごとに100万局、計5,200万局と記載される。配布元はランダム打ちの途中を学習から除外するよう推奨する。評価関数生成などへの利用は認められるが、原対局データの再配布は禁止される。

この棋譜版は対局単位の分割候補として調査できるが、旧test、旧開発対局、Game Analysis、正式独立評価資産、trainとの対局・D4・色交換の重複を検査する前に独立testとは呼べない。ランダム開始局面の分布や資産を除外する具体的方法・seed・件数・hash・教師条件・最大予算を事前登録し、データ量や容易さを見て事後に選び直さない。

同ページの2025-02-02公開の7.4.0/7.5.1データは、15石以下を探索値からのnegamax、16石以上を自己対戦の終局結果として説明している。どちらも単純に現在の7.8.2 level 5の親候補手探索値と同じ教師値とみなさない。公開形式は各行に盤面とスコアを記載するもので、同じ対局由来の局面を判別できる対局IDはこの説明にない。対局単位の分割・漏洩検査に必要な来歴を確保できない場合、今回の分割契約を満たす学習・独立testとして無条件に利用しない。配布条件を守るためデータ本体はGitへ入れない。
