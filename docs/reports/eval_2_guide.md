# Eval-2 実行・再開手順

## 1. 共通前提

- 対象ブランチ: `research/eval-2`
- 作業場所: `evaluation_results/worktrees/eval-2`
- 使用 Python: `C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe`（Windows の `py` ランチャーや WindowsApps エイリアスは使用しない）
- 教師台帳 `../eval-1b/research_data/eval-1b/dataset.sqlite3`（SHA-256: `1d56ea5a8641318962d91e5a281abc834a55a8ed1fac12926c43fa7b3b57fb6a`）、保護資産、凍結 Candidate-C、正式独立評価資産は変更しない。

## 2. Stage A / A2（学習・候補選定）

- **Stage A** (`eval-2-stage-a-learning-20261223-01`): 完了済み（24/24）。
- **Stage A2** (`eval-2-stage-a2-learning-20261224-01`): 完了済み（2/2）。
- 状態・集計確認:

```powershell
C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe -B -m tools.eval_2_runner status research_data/eval-2-stage-a2
C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe -B -m tools.eval_2_runner analyze research_data/eval-2-stage-a2
```

## 3. Stage B（大規模探索検証）

- **Stage B** (`eval-2-stage-b-search-20261224-01`): 完了済み（42/42）。
- 状態・集計確認:

```powershell
C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe -B -m tools.eval_2_stage_b status research_data/eval-2-stage-b
C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe -B -m tools.eval_2_stage_b analyze research_data/eval-2-stage-b
```

## 4. Stage C / C2（開発用対局）

- **Stage C 主実験** (`eval-2-stage-c-match-20261224-01`): `eval2_lines` vs 凍結 Candidate-C（6.5秒 20ペア・40局）および `w0_s5_9s`（9.0秒 20ペア・40局）。
- **Stage C2 追補実験** (`eval-2-stage-c2-l4-20261224-01`): `eval1b_l4` vs 凍結 Candidate-C（6.5秒 20ペア・40局）および `w0_s5_9s`（9.0秒 20ペア・40局）。

```powershell
# 独立バックグラウンド起動（二重起動は lock / state PID で防止）
C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe -B -m tools.eval_2_stage_c launch research_data/eval-2-stage-c --stage c

# 状態確認（PID・生成時刻・alive 確認）
C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe -B -m tools.eval_2_stage_c status research_data/eval-2-stage-c

# 集計（完了ペア・勝敗・勝点率・95%信頼区間・深度・NPS・安全性）
C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe -B -m tools.eval_2_stage_c analyze research_data/eval-2-stage-c

# Stage C2（別ディレクトリへ分離実行）
C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe -B -m tools.eval_2_stage_c launch research_data/eval-2-stage-c2 --stage c2
C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe -B -m tools.eval_2_stage_c analyze research_data/eval-2-stage-c2 --stage c2
```

- 中断時は `launch` を再実行すれば `tools.development_pairs.run_pairs(..., resume=True)` により `complete.json` と `environment.json` を照合して完了済みペアをスキップし、未完了ペアから再開する。
- 他の高負荷実験や `tools/quality.py` Full と同時実行しない（時間制限探索の計測精度・NPS への干渉を防ぐため）。
