# manual_mt_v1

Candidate-B（`20261214-02`）で正式採用したManual MTの凍結研究基準です。評価対象は高速Bitboard、固定Manual W0、Alpha-Beta、時間優先型反復深化、Static Move Ordering、TT無効です。

W0 = `(100, 32, 5, -6, 25, -35, -12, 0)`。

CPython 3.13.5で実行する場合は、次の環境変数を設定してから `python -B reversi.py` を実行します。

```powershell
$env:REVERSI_MANUAL_EVALUATION = 'manual-mobility'
$env:REVERSI_RESEARCH_DEPTH = 'time'
$env:REVERSI_MOVE_ORDERING = 'static'
$env:REVERSI_BOARD_BACKEND = 'bitboard'
python -B reversi.py
```

評価は同一ノード数・同一CPU時間ではなく、同じ外部genmove期限における実用棋力を比較しました。登録、統計、判定の詳細は `docs/reports/submission_candidate_b_final_review.md`、機械可読な資産一覧は `manifest.json` を参照してください。提出ZIPとは別の研究基準です。
