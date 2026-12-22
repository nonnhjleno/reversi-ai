# Eval-1の操作と再開

`research/eval-1` の専用worktreeをルートに使う。学習にはNumPyがある直接CPython 3.13.5を使用した。長時間処理と探索時間計測は同時に実行しない。過去の実験ディレクトリは再利用時も原証拠として保持する。

1. [配布元と取得条件](eval_1_sources.md)に従い、WTHORデータと教師ZIPを `research_data/eval-1/` に取得する。教師ZIPを同ディレクトリに展開する。
2. `python -B -m tools.eval_1_data research_data/eval-1` で棋譜を検証し、SQLite台帳を作る。対局はD4棋譜列のハッシュで分割し、既採用の盤面とD4同値または手番交換同値の行は採らない。
3. `python -B -m tools.eval_1_data research_data/eval-1 --teacher <教師exe> --level 5 --limit 4096` で教師値を保存する。`--limit` はその実行で追加する上限である。再開前にSQLiteで `SELECT COUNT(*) FROM label WHERE level=5 AND rank=0` を確認し、4,096から引いた残数を渡す。実行中の排他ロックはプロセス終了時に解放される。未確定バッチは手順を再実行して取り直し、既に確定したラベルは再利用する。
4. `python -B -m tools.eval_1_train research_data/eval-1/pilot.sqlite3 research_data/eval-1/models.json` で学習する。既存の出力がある場合は保存先に新しい名前を指定する。
5. `python -B -m tools.eval_1_bench development research_data/eval-1/pilot.sqlite3 research_data/eval-1/models.json <回帰JSON> research_data/eval-1/development.jsonl` で探索と通信を測る。回帰JSONは既存Game Analysisの `regression_benchmark.json` を読む。出力は各計測後に追記される。中断した出力は保全し、別の出力名で計測を取り直す。
6. `python -B -m tools.eval_1_active research_data/eval-1 <教師exe>` を探索計測後に実行する。初回は元台帳を複製する。部分完了時は `active-plan.json` と `active.sqlite3` を再利用する。同じ引数で再開できる。
7. `python -B tools/quality.py` で必須品質検査を実行する。公開されていない棋譜、原候補値、外部バイナリをGitへ追加しない。

`teacher/` のバッチ別JSONにコマンド引数・入力局面ID・stdin、`.stdout` と `.stderr` に教師の生出力がある。実行中は `progress.jsonl` に生成プロセスのPIDと完了件数、暫定残時間を追記する。各バッチの実終了値またはタイムアウトを `.exit.txt` に保存する。台帳の `position.final_margin` は実際の対局結果を手番基準にした石差であり、`label.value` は外部教師の探索値である。Game Analysisの値は参照用の開発値で、教師の石差とは別に集計する。

- [パイロット](eval_1_pilot.md)
- [学習スクリーニング](eval_1_screening.md)
- [探索比較](eval_1_search_screening.md)
- [教師配分比較](eval_1_active_learning.md)
