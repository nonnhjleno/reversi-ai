# Eval-2 教師合法手監査の事前記録

ID `eval-2-teacher-legal-audit-01`。モデル選定や教師精度評価には使わない、保存済み教師行の全件構造監査。対象はEval-1B `dataset.sqlite3` のlabel全行と対応positionで、SHA-256 `1d56ea5a8641318962d91e5a281abc834a55a8ed1fac12926c43fa7b3b57fb6a`。分割を変更しない。旧testを学習に使用せず、seed、モデル、教師生成、追加データはない。

`evaluation_results/eval-2-initial/teacher-legal-audit.py.txt` のSHA-256は `a0e027b59a49f0c97dc0fe64e946ff340a68a2f4b090b9b9874cc2258c29b512`。直接CPython 3.13.5、1プロセス。`reversi_player/bitboard.py` は `825398d6c195e12a250893e6048d69fb431d75614261ab1dd29fdd8a774035c9`、`tools/eval_1b_teachers.py` は `b4cd0310e6b09bb1d6f8898b7c651580311adb5de270fc52c08257bd4c8bf56e`、`tools/eval_1_data.py` は `64ff31a6e09f646c9bc7ca05870a45132746c822a72d2b5d31d7ce6faca0ba29`。source fingerprintはこの個別hashの組とする。

台帳をmode=ro・immutableで読み、局面・levelごとに既存BitPositionの合法手集合と全保存候補手を比較する。重複手、rankの連続性、rank 0の最大値、nodes非負も検査する。期待する対象は103,808局面・level組。結果はsplit・level別件数、不一致件数と先頭20件、開始・終了時の台帳hash、経過時間を `evaluation_results/eval-2-initial/teacher-legal-audit.json` に新規保存し、標準出力・実終了値も別途保存する。これは独立oracleではなく教師値の正解も検証しない。

最大実行時間30分。hash不一致、例外、不一致または非zero終了では停止して原出力を保全し、原因と再試行条件を記録する。実行条件を事後変更せず、出力を上書きしない。監査成功後も独立test確保とD4・色交換による分割漏洩検査を別途行う。
