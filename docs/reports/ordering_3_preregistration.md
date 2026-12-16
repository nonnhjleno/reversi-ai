# Ordering-3 開発用対局実験 事前登録

- 状態: `preregistered`（初回起動の技術的障害を 1.1 に記録）
- 種別: 開発用の記述的比較（正式な Candidate-C 独立評価ではない）
- 本番実験 ID: `20261216-03`
- Smoke 実験 ID: `20261216-02`
- 本番設定: `configs/ordering_3/20261216-01.json`
- 本番出力: `evaluation_results/ordering-3/20261216-03`
- 初回起動: `20261216-01`（診断 1 ペアのみ、解析対象外）
- Smoke 出力: `evaluation_results/ordering-3/20261216-02`
- 実装: `tools/ordering_3.py`
- 固定 Benchmark Set: `benchmark_sets/ordering_3/20261216-01.json`
- 事前登録日時: 2026-12-16（JST）

## 1. 目的と範囲

時間優先の反復深化探索において、合法手の順序付けだけを変えた 6.5 秒同条件の対局を行う。
`manual_mt_v1` の W0 評価、Bitboard、Alpha-Beta、転置表なし、時間優先反復深化を固定し、
静的順序、Killer、Killer+History、適応 EKH M1 の 2 方式を比較する。

これは開発用のスクリーニングであり、正式な Candidate-C の独立評価ではない。
本実験の結果だけを根拠に候補を正式採用しない。正式採用には、別の独立した事前登録・
独立開局・独立 seed による評価が必要である。本実験の開局・seed・結果を、その独立評価に
流用しない。

### 1.1 初回起動の診断と再登録

2026-12-16 06:24 JST の初回起動 `20261216-01` は、最初のペア `01-s1` で
プレイヤー A の起動 `name` 応答が 4.877 秒となり、起動期限 4.855 秒を超えた。
探索・順序付けは開始されておらず、対局は 0 局、診断 1 ペアのみである。
証拠は `evaluation_results/ordering-3/20261216-01` に保全し、解析対象外とする。

設計・固定条件・開局・seed・対局数は変更せず、OS のファイルキャッシュを温めた後、
本番実験 ID `20261216-03` として再起動した。`20261216-01` の診断ペアは
再試行・流用せず、`20261216-03` の 60 ペアを本番解析に使う。

## 2. 固定条件

| 項目 | 固定値 |
|---|---|
| 評価関数 | `manual-mobility`（W0、重み `[100, 32, 5, -6, 25, -35, -12, 0]`） |
| 盤面 | Bitboard |
| 探索 | Alpha-Beta、時間優先反復深化 |
| 転置表 | 無効（容量 0） |
| 内部探索上限 | 6.5 秒（`6_500_000_000 ns`） |
| 応答目標 | 7.0 秒（`7_000_000_000 ns`） |
| 外部 genmove 期限 | 10 秒 |
| 起動期限 / 通常コマンド期限 | 5 秒 / 1 秒 |
| 深さ上限 | 固定 d6 上限を置かない。`REVERSI_RESEARCH_DEPTH=time` により残り空きマス数まで |
| ワーカー数 | 1 |
| 先後 | 1 ペア = 同一開局で色を交換した 2 局 |

両プレイヤーに同じ記述的設定 `{"format_version": 2, "budget": {"kind": "unknown"}, "search": {}}`
を渡す。予算は不明・記述的として扱い、予算検証の成功を要求しない。
プレイヤー側 wrapper は `REVERSI_` 環境変数を消去した後、上記の固定設定だけを明示する。

## 3. 比較と対局数

| ID | A（focus） | B（reference） | ペア数 | 対局数 |
|---|---|---|---:|---:|
| s1 | `static` | `killer` | 12 | 24 |
| s2 | `static` | `killer-history` | 12 | 24 |
| s3 | `static` | `adap-int-ekh-m1` | 12 | 24 |
| s4 | `static` | `adap-d3-ekh-m1` | 12 | 24 |
| s5 | `adap-int-ekh-m1` | `adap-d3-ekh-m1` | 12 | 24 |

合計 60 ペア、120 対局。各比較は最低 24 対局（12 ペア）であり、
「主要比較あたり 24–48 対局」の下限を満たす。

対局順は opening index ごとに比較順を巡回させ、ペア単位で実行する。
各ペアは同じ開局を使い、leg 0 と leg 1 で先後を交換する。

## 4. 開局

- 生成: `harness.openings.generate_population(512, 12, 202612160501, purpose='development')`
- 選択: `harness.openings.select_entries(eligible, 13, 202612160511)`
- 本番 12 開局、Smoke 1 開局。Smoke 開局は本番に使わない。
- 除外: A2 監査の履歴 case/orbit、A1 の case/orbit、A2 の production/smoke 開局。
- 除外前 512 件、除外後 512 件、選択 13 件、履歴との重複 0。
- 12 placement の開発用開局のみ。held-out 開局は使わない。

監査証拠:

- `evaluation_results/ordering-3/openings/20261216-01/opening-population.json`
- `evaluation_results/ordering-3/openings/20261216-01/opening-eligible-population.json`
- `evaluation_results/ordering-3/openings/20261216-01/opening-audit.json`

Benchmark Set の SHA-256:
`81952abbb0f20714cc7d518e0ad7730f0654ce33968bc443807252058b27f7e8`

## 5. Seed

| 用途 | Seed |
|---|---:|
| 開局生成 | `202612160501` |
| 開局選択 | `202612160511` |
| 対局・役割 | `202612160531` |
| Harness 内選択 | `202612160532` |
| Bootstrap | `202612160533` |

`evaluate` には `games=2`、開局母集合 1 件、`selection_seed=202612160532` を渡す。
開局母集合が 1 件のため、Harness 内選択は当該 1 件に固定される。

## 6. ソース固定

- コード・設定 commit: `5a49b9b85ae904747ed11ea2a34404d13407dd2b`
- 先行する実装 commit: `3bce6391f2b8a502119de0740d58439204573a95`
- メタデータ更新 commit: 本 commit（`target_commit` と本書だけを更新し、ソース bytes は変更しない）
- 実行時は clean worktree を要求し、`HEAD` が対象 commit の子孫であることを確認する。
- 実行ディレクトリ: リポジトリルート `C:\School\2026\後期\00_授業資料\情報学演習Ｂ`
- 専用 worktree は起動前に削除した。Windows の `core.autocrlf=true` により
  worktree 展開時の改行変換で `source_manifest` と bytes が一致しなかったためである。
  本番は clean なリポジトリルートから実行し、起動時に 31 ファイルの SHA-256 を
  再検証する（起動前の実行環境修正）。
- 実行ファイル: `C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe`
- 実行時 Python: 3.13.5

`source_manifest` は以下を含む 31 ファイルの SHA-256 を記録する。

- `harness/*.py`
- `reversi_player/*.py` と `reversi_player/*.json`
- `tools/ordering_3.py`、`tools/__init__.py`、`tools/development_pairs.py`、
  `tools/experiment_environment.py`、`tools/manual_b_backend.py`、`tools/phase7_longrun_os.py`
- `baselines/manual_mt_v1/manifest.json`、`baselines/manual_mt_v1/response_config.json`

Manifest の正規化 JSON に対する SHA-256:
`87919dda8c5af72a7ddc47ff56ebe24eea339594afe8e852521866e401362486`

実行時は設定内の `source_manifest` と現在のファイル bytes を照合し、不一致なら起動しない。
登録ファイル `registration.json` に実際の `HEAD`、設定 hash、Benchmark Set hash、
スケジュール hash、Python、実行環境を保存する。

## 7. 実行順序・中断・再開

1. 本番は `launch --mode production` で独立プロセスとして起動する。
2. `run.lock` を実行全体で保持し、`launch.lock` と PID/creation time の照合で二重起動を防ぐ。
3. ペア境界でのみ `pause.request` を確認する。対局中のペアは分割しない。
4. Pause 要求時は `pause-ack.json` と `run-state.json` を保存して終了する。
5. `resume` は登録・スケジュール・ソース hash を再検証し、完了済みペアを再検証して再利用する。
6. 未完・失敗 attempt は保全し、完了ペアとして数えない。
7. 環境（電源・CPU 比・スタンバイ）が停止条件を満たした場合は、証拠を保存して停止する。
   対局結果を捏造・書き換えしない。

## 8. 統計と判定ラベル

- 解析単位: 開局ペア（色交換した 2 局の平均）
- 主端点: focus 側の勝点率（勝ち 1、引き分け 0.5、負け 0）
- 区間: 適格ペアに対する percentile bootstrap、20,000 反復、95% 信頼区間
- 石差: ターミナル盤面の focus 側石数差。同じく bootstrap 区間を報告
- 乱数: `202612160533` を基準に比較 index を加算。石差は +100 を使用

| ラベル | 条件 |
|---|---|
| `focus_superiority_supported` | 勝点率の 95% 区間下限 > 0.5 |
| `focus_inferiority_supported` | 勝点率の 95% 区間上限 < 0.5 |
| `focus_noninferiority_supported` | 勝点率の 95% 区間下限 > 0.45 |
| `undetermined` | 上記以外 |
| `undetermined_no_eligible_pairs` | 適格ペア 0 |

これらは開発用の記述的ラベルであり、採用・不採用の決定ではない。
正式採用は行わない。

## 9. 適格性と補助確認

適格ペアの条件:

- `contracts.inspect_evaluation` の `integrity_errors` が空
- `gameplay.status == "verified"` かつ `coverage.status == "verified"`
- 両 leg が `complete` かつ `protocol_status == "verified"`、`error` なし、異常終了なし
- 色交換が成立（A が黒の leg と白の leg が各 1）
- 外部応答が 7 秒を超えない
- 保存された全着手を棋譜・通信・保存探索記録から再検証できる

補助的に以下を報告する。

- 内部探索 6.5 秒超の件数、stop deadline offset、stop reason
- 平均完了深さ、nodes、leaves、探索秒
- 7 秒超応答、プロトコル異常、exit code 異常
- 色別の勝点と平均石差
- 診断ペア数とその理由

診断ペアは保全し、主推定から除外する。自動再試行はしない。

## 10. 集計

`python -B -m tools.ordering_3 analyze --config configs/ordering_3/20261216-01.json --mode production`

出力:

- `evaluation_results/ordering-3/20261216-03/analysis.json`
- `evaluation_results/ordering-3/20261216-03/analysis.md`
- `evaluation_results/ordering-3/20261216-03/status.json`

比較ごとに `scheduled_pairs`、`eligible_pairs`、`diagnostic_pairs`、`games`、
勝点率と区間、平均石差と区間、over-7 秒、over-6.5 秒、faults、error_count、深さ指標を含める。

## 11. 計算環境

- 計算機: `LAPTOP-9NCN6GKI`
- OS: Windows 11（`Windows-11-10.0.26300-SP0`）
- Python: 3.13.5（Windows AMD64）
- AC 接続、バッテリー停止閾値 20%
- CPU 比の境界上限 1.20
- `SetThreadExecutionState` によるプロセス単位のスリープ抑止
- ワーカー 1（同時対局なし）

## 12. 実行コマンド

本番起動:

```powershell
python -B -m tools.ordering_3 launch --config configs/ordering_3/20261216-01.json --mode production
```

状態:

```powershell
python -B -m tools.ordering_3 status --config configs/ordering_3/20261216-01.json --mode production
```

Pause / Resume:

```powershell
python -B -m tools.ordering_3 pause --config configs/ordering_3/20261216-01.json --mode production
python -B -m tools.ordering_3 resume --config configs/ordering_3/20261216-01.json --mode production
```

Smoke:

```powershell
python -B -m tools.ordering_3 launch --config configs/ordering_3/20261216-01.json --mode smoke
python -B -m tools.ordering_3 status --config configs/ordering_3/20261216-01.json --mode smoke
```

## 13. 既知の限界

- 本実験は開発用であり、正式な Candidate-C 独立評価ではない。
- 6.5 秒は内部探索の上限であり、外部応答 7 秒・genmove 10 秒とは別である。
- 時間優先のため、完了深さは局面・順序・マシン負荷で変動する。
- Ordering-2 の既知の残課題（Screen 1 の旧 `timed_search.py` bytes 未保全、
  8/10/12 空きの一部に独立 oracle なし、初回 quality の `os.link PermissionError`）は
  本実験の目的外であり、本実験で解決済みとは主張しない。
- 本実験の結果を、独立評価の開局・seed・結果へ流用しない。
