# Eval-1B証拠inventoryの再照合条件

ID `eval-2-eval1b-inventory-audit-01`。旧Eval-1Bアーカイブの保全状態を検査する読み取り専用監査であり、モデルの選定・学習・教師生成ではない。品質Fullが進行中のため、高負荷の処理を重ねずFull終了後に実行する。

入力は元のEval-1B worktreeの `evaluation_results/eval-1b-evidence.zip`（SHA-256 `ff6e492adda88b50668e48a1208a400d5e5792b4ce54607427d447290da546ad`、129,799,421 bytes）と `eval-1b-evidence.inventory.json`（SHA-256 `205b0d8b79d289d32f6abc8f296593521c80e3b7937874a7ec903f5686051948`、7,317ファイル）。照合コードは `evaluation_results/eval-2-initial/eval1b-inventory-verify.py.txt`、SHA-256 `98da83c996cde7ac89131ab5e73b92c57b11bfcf1ca2f08c817c88b96d02cda8`。直接CPython 3.13.5と既存 `tools.quality.run_step` を使い、実行argv・標準出力・終了値・外部上限15分を保存する。

ZIPをディスクへ展開せず、全ファイルの名前・重複・バイト数・SHA-256を台帳と照合し、読み込み時にZIP CRCも検査する。入力の前後hash、ファイル件数、不一致件数と先頭20件を新規JSONへ保存する。例外、未完了、入力hash不一致、件数不一致、非zero終了はいずれも成功と扱わず、ログを保持して原因を調べる。上書きや未確認での自動再試行はしない。model、seed、data splitは対象外。
