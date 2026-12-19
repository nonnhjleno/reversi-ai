# Windows子プロセス起動・メモリ計測の改善 完了報告

## 対象とブランチ

- 作業元: `main`（HEAD `96f081d`、`origin/main` より1コミット先行）
- 変更対象は未コミットの6ファイルのみ。今回の変更専用ブランチ `fix/windows-process-management` に独立コミットし、`main` への統合とpushは行わない。
- 実験条件・採否基準・Candidate-C凍結版は変更しない。

## 原因と変更内容

Windowsで子プロセス起動や`taskkill`がコンソールウィンドウを生成し、実行中のちらつきや外部プロセス起動の影響を与えていた。また、Phase 9-Bのメモリ計測は毎回PowerShellを起動して`PeakWorkingSet64`を取得しており、追加の子プロセスとウィンドウ生成を伴っていた。

| ファイル | 変更 |
|---|---|
| `harness/protocol.py` | 対局子プロセスの起動flagsに`CREATE_NO_WINDOW`を追加（`CREATE_NEW_PROCESS_GROUP`と併用）。`abort()`の`taskkill`にも`CREATE_NO_WINDOW`を指定。timeout値（起動・コマンド・taskkill 3秒）は変更なし。 |
| `harness/evaluate.py` | Game Quality解析の`subprocess.run`をWindows限定で`CREATE_NO_WINDOW`付きにした。非Windowsでは従来どおり。 |
| `reversi_player/web.py` | GUI操作用子プロセスの`Popen`をWindows限定で`CREATE_NO_WINDOW`付きにした。stdin/stdoutのパイプ設定は維持。 |
| `tools/quality.py` | 品質runnerの子プロセス起動と`_terminate()`の`taskkill`に`CREATE_NO_WINDOW`を追加。tree停止・timeoutの順序と上限（taskkill 15秒、wait 5秒）は変更なし。 |
| `tools/phase9b_compare.py` | `_peak_bytes()`のPowerShell起動を、Win32 API（`OpenProcess`＋`GetProcessMemoryInfo`＋`CloseHandle`）に置換。非Windowsは従来どおり`None`、取得失敗は`OSError`、ハンドルは`finally`で解放。 |
| `tests/test_harness.py` | mockした`subprocess`へ`CREATE_NO_WINDOW`を追加し、Windows時の期待flags（`0x08000200`）と`taskkill` kwargsを更新。 |

## 検証結果

- `CREATE_NO_WINDOW`確認: すべてWindows判定（`sys.platform == 'win32'`または`os.name == 'nt'`）の内側だけで指定。パイプ・ファイルリダイレクト・`capture_output`の設定は変えておらず、終了処理とtimeout値も不変。`tests/test_harness.py`のOS別mock試験を更新済み。
- Win32メモリ計測確認: 非Windowsでは関数冒頭で`None`を返し、`ctypes.WinDLL`を参照しない。`OpenProcess`失敗時はハンドルなしで`OSError`、`GetProcessMemoryInfo`失敗時は`OSError`を送出し、`finally`で`CloseHandle`する。取得値は従来と同じピークworking set（`PeakWorkingSetSize`）。呼出側`tools/phase9b_compare.py`と`tools/phase11_compare.py`の互換性は維持。
- Speed-3確認: 事前登録は`configs/speed_3/20261219-01.json`（experiment `speed-3-20261219-01`、base commit `0db5498`）。登録済みsource hashは`evaluation_results/worktrees/speed-3/evaluation_results/s3r/registration.json`にあり、作業ツリーの`harness/protocol.py`（`4d540168...`）と`reversi_player/web.py`（`5ee966ce...`）は登録値と一致。今回の変更は`main`側の別作業ツリーにあり、Speed-3作業ツリーと実行中データには未適用のため既存実行へ影響しない。将来この変更をSpeed-3作業ツリーへ適用すると、`_sources()`のハッシュ不一致で再開が`source_changed`となるため、再登録が必要。探索条件・判定基準・Candidate-C凍結版への変更はない。
- Quality Full再利用: `evaluation_results/quality-04ea64245e4441dd984d221a3ae9f215`に対して`tools.quality.verify_quality_report`を実行し、`VERIFY PASS`（scope `full`、source hash一致、publication検証成功、quality.json sha256 `9dbeefc9ac8b54d59c502d1a28307572e980c0cfaaccf7eb679a1f7230fce289`）。11工程すべて成功の既存証拠が現在の変更後ソースと一致したため、Quality Fullは再実行していない。

## 残存課題

- 実際の画面でウィンドウのちらつきが解消したかは目視確認していない。flags追加による原因除去であり、表示上の改善は未確認。
- Win32 APIのメモリ計測は既存のWin32実装（`tools/tt_1.py`）と同じ方式だが、`_peak_bytes()`専用の新規単体試験や実機での成功・失敗経路の直接確認は追加していない。既存のQuality Fullは成功している。
- 非Windows実環境での実行は未実施（OS分岐とmock試験のみ確認）。
- 今回の範囲外である他ツールの`subprocess`呼出しは変更していない。
