# Eval-3 実行・再開手順

## 1. 共通前提

- 対象ブランチ: `research/eval-3`
- 作業場所: `evaluation_results/worktrees/eval-3`（以降のコマンドはこのフォルダをルートとする）
- メインPython: `C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe`（環境変数 `PYTHONUTF8=1`、`PYTHONPATH=.`。Windowsの `py` ランチャーやWindowsAppsエイリアスは使わない）
- 固定資産・Eval-2以前の原証拠・正式独立評価データは変更しない。`main` への統合やpushは行わない。
- 重い処理は既存の自律ランナー（`launch`）で1論理コア・1ワーカーに固定し、AC電源・通常優先度で実行する。実行中に対象ソースや設定を変更せず、他の高負荷処理やQuality Fullを並行させない。

## 2. 完了済みStageと証拠

| Stage | 実行ID | 原証拠 | 状態 |
|---|---|---|---|
| A | `eval-3-stage-a-20261227-01` | `research_data/eval-3-stage-a/` | 完了（4/4、失敗0） |
| A2 | `eval-3-stage-a2-20261227-02` | `research_data/eval-3-stage-a2/` | 完了（2/2、失敗0） |
| B | `eval-3-stage-b-20261227-01` | `research_data/eval-3-stage-b/` | 完了（105ファイル、失敗0） |
| C | `eval-3-stage-c-20261227-01` | `research_data/eval-3-stage-c/` | 完了（48/48、失敗0） |
| D | `eval-3-stage-d-20261227-01` | `research_data/eval-3-stage-d/` | 完了（PID 17304、失敗0） |
| D2 | `eval-3-stage-d2-20261227-02` | `research_data/eval-3-stage-d2/` | 完了（PID 69472、失敗0） |

各Stageの `inventory.json` はハッシュ照合済み。詳細な結果と限界は [eval_3_final.md](eval_3_final.md) を参照する。

無効実行の保全先（合格実行と混同しない）:

- `research_data/eval-3-stage-a2-invalid-run1`
- `research_data/eval-3-stage-d-invalid-run1`
- `research_data/eval-3-stage-d-invalid-run2`
- `research_data/eval-3-stage-d-invalid-launch1`

## 3. Stageの開始・状態確認・集計

各ランナーは `launch`・`run`・`status`・`analyze` を受け付ける。既存の完了済みStageを再実行する必要はない。

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='.'
$py = 'C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe'

# 例: Stage A2の状態確認と再集計
& $py -B -m tools.eval_3_stage_a2 status research_data/eval-3-stage-a2
& $py -B -m tools.eval_3_stage_a2 analyze research_data/eval-3-stage-a2

# 起動する場合（二重起動はロックとstate PIDで防止される）
& $py -B -m tools.eval_3_stage_b launch research_data/eval-3-stage-b
& $py -B -m tools.eval_3_stage_c launch research_data/eval-3-stage-c
& $py -B -m tools.eval_3_stage_d launch research_data/eval-3-stage-d
& $py -B -m tools.eval_3_stage_d2 launch research_data/eval-3-stage-d2
```

- Stage A/A2は各 `tools/eval_3_stage_a.py`・`tools/eval_3_stage_a2.py`、Bは `tools/eval_3_stage_b.py`、Cは `tools/eval_3_stage_c.py`、Dは `tools/eval_3_stage_d.py`、D2は `tools/eval_3_stage_d2.py` を使う。
- Stage Dは対象rootに固定候補 `finalists.json`（SHA-256 `6a5ae497f43b6323b2ea400f2ca21265402c9011629ab7722448f4a1e9645bbe`）が必要。無効実行のディレクトリへ移動させない。
- Stage D2は完了済みStage Dのrootとinventory・scheduleメタデータを検証できる場合だけ既存4ペアを再利用する。検証できない場合は20ペアすべてを新規実行する。
- 途中中断時は同じrootへ `launch` を再実行すると、完了チェックポイント・完了ペアを検証して未完了分から再開する。観測タイムアウトだけを理由に多重起動しない。
- 実行後は `worker-exit.json` の `status` と実終了、`inventory.json` の全ファイルハッシュを確認する。

## 4. Python 3.14・プロトコル・CP932検証

検証結果は `research_data/eval-3-validation/`（[inventory.json](../../research_data/eval-3-validation/inventory.json)、16ファイル）に保存済み。主な証拠は [py314_parity_compare.json](../../research_data/eval-3-validation/py314_parity_compare.json)、[py314_protocol.json](../../research_data/eval-3-validation/py314_protocol.json)、[cp932_regression.json](../../research_data/eval-3-validation/cp932_regression.json)。

- Python 3.14実行ファイル: `../eval-1/research_data/eval-1/py314/python.exe`（embeddable環境のため、検証スクリプトではworktreeルートを `sys.path` へ追加する）
- 検証の再現に使った一時スクリプトのSHA-256は `inventory.json` の `temporary_scripts` に記録した。検証を再実行する場合は新しい保存先を使い、既存の証拠を上書きしない。
- CP932回帰テスト単独実行:

```powershell
& $py -B -m pytest -q tests/test_quality.py::test_decode_windows_cli_output_handles_cp932_and_utf8
```

## 5. 品質ゲート

変更後の最終確認はルートで次を実行する。

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='.'
& 'C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe' -B tools/quality.py
```

- 結果は `evaluation_results/quality-<hash>/quality.json` に保存される。失敗試行も証拠として残し、合格扱いしない。
- 品質ゲートの成功は正式なAI評価資格や棋力改善を意味しない。
