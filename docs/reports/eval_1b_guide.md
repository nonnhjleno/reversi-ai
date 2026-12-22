# Eval-1B 実行・再開手順

実験IDは `eval-1b-20261222-01`。専用worktreeのルートで直接CPython 3.13.5を使用する。初段の固定条件は[事前登録](eval_1b_preregistration.md)を参照する。

```powershell
python -B -m tools.eval_1b start research_data/eval-1b
python -B -m tools.eval_1b status research_data/eval-1b
python -B -m tools.eval_1b pause research_data/eval-1b
python -B -m tools.eval_1b resume research_data/eval-1b
python -B -m tools.eval_1b analyze research_data/eval-1b
```

`start` または `resume` は既存のWindows分離起動APIを使い、起動PIDを返す。直接の `worker` 呼び出しは故障調査用。処理中の二重起動はロックとPIDの生成時刻で防ぐ。`pause` は次の教師バッチ境界で停止する。停止を確認してから `resume` を実行する。途中の `state.json` やSQLiteを編集すると再現性が失われる。

`state.json` は最新状態、`events.jsonl` はPID・件数・速度・ETA・メモリ・電源・空き容量の追記履歴。起動時のPID照合情報は `pending.json`、実行とエラーのログは `worker-*.log`。終了状態を `state.json` に保存する。教師の引数・stdin・stdout・stderr・終了コードは `teacher/` の各バッチに保存する。台帳 `dataset.sqlite3` の `source` は年度別取り込みのチェックポイント、`label` は教師完了のチェックポイントである。ログに成功があっても、台帳で照合済みの行を完了と数える。

ソース・入力ハッシュが異なる場合は停止する。失敗時は当該バッチと状態の原因を確認する。仕様の変更が必要な場合は旧状態と原証拠を保全し、追補登録と別ランの扱いを決める。外部教師の実行ファイル・係数と旧台帳はEval-1の所定位置から読み取り専用で参照する。

計算終了後は `analyze`、`teacher-comparison.json`、`fit-*.json` を確認し、後続の高精度教師、能動学習、固定・時間探索、Game Analysisと開発用対局の条件を結果観測前に補う。正式独立評価の資産やtestを学習調整に使わない。探索性能計測・対局と教師生成は同時に行わない。
