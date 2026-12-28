# Eval-3 事前登録（速度・軽量化・ハイブリッド・TT 再検証）

- 実験ID: `eval-3-20261227-01`
- 基準コミット: `ae83458`（`research/eval-2` 先端）。作業ブランチは `research/eval-3`、作業場所は `evaluation_results/worktrees/eval-3`。
- 登録日: 2026-12-27（JST）。本登録を書いた後に Stage A〜D の本計測を開始する。
- 制約: Eval-2 以前の原証拠・固定資産・正式独立評価データを変更しない。`main` へ統合せず push しない。Candidate-C を変更しない。Candidate-E の正式100局評価、凍結、採用、提出、Book-1+ は行わない。7テーマ（4.1〜4.7）を省略・並べ替えず、Stage A〜D で扱う。

## 1. 目的と固定資産

Eval-2 で最も実戦成績が高かった `Eval-1B L4`（約7.26 µs/eval、6.5秒開発対局81.25%）を基準に、パターン評価器の計算費用・表現・近似・段階別混合・TT併用を調べ、6.5秒・9.0秒条件下で候補E準備に使える構成を選ぶ。速度だけの変更は評価値の完全一致を前提とし、量子化・ハイブリッドなど意図的に値を変える変更は品質と棋力を別に測る。

固定入力（変更しない。Stage 開始時に実 bytes の SHA-256 を再照合する）:

| 資産 | パス | SHA-256 |
|---|---|---|
| 教師台帳 | `../eval-1b/research_data/eval-1b/dataset.sqlite3` | `1d56ea5a8641318962d91e5a281abc834a55a8ed1fac12926c43fa7b3b57fb6a` |
| L4 重み | `../eval-1b/research_data/eval-1b/fit-100000.json` | `584b82be00d83353ec1bf049f7e68bc79f436dee07ac8d78c32bf7c0b3d78dff` |
| Eval-2 lines | `../eval-2/research_data/eval-2-stage-a2/checkpoints/stage-101066-lines_lin_reg_r20.model.json` | `351a18c2c523e80cad3820a3dfe36481685991fcc8b9b65cb0fc90e2e0f06109` |
| Eval-2 rich | `../eval-2/research_data/eval-2-stage-a2/checkpoints/stage-101066-rich_lin_reg_r20.model.json` | `e0fa0e77cb4d77e62918c8dc3323d0293351c53413f555e4507a140e2975bc3b` |
| 保護対局一覧 | `../eval-2/research_data/eval-2-stage-a2/protected-games.json` | `2d3a9e59838afd40750b1526075d781316d1088b532f2aa3d340a52cbf793fb8` |
| Game Analysis 回帰 | `../game-analysis-1/evaluation_results/game-analysis-1/20261219-01/regression_benchmark.json` | `4a48a874c0a15c495492d5573129f60d9ba4fd1cb138b289a2f69f1e939446c1` |
| 開発序盤 | `benchmark_sets/phase0/development.json` | `59dcc82a4365dfbad5403a834558fe66d8522c3e9d8d3a4cfaee7f388db34c13` |
| 凍結 Candidate-C ZIP | `submissions/candidate-c/ranger-candidate-c-adap-d3-ekh-m1-20261218-2a891a8.zip` | `0e0ac3ce5604684b50ca7b0dbfc5b82575e36c1a80a72c844f95593349c48d91` |

データ分割:

- 教師 positions は既存 `read_candidates(..., 'validation', 2211)` の固定順（保護対局除外済み）のみを使う。`test` 分割と正式独立評価データは使わない。
- ハイブリッド境界の調整は、validation 2211 の対局IDを `SHA-256(game_id)` の最下位ビットで決定的に2分割した `tune`（偶数）だけで行い、`holdout_validation`（奇数）で検証する。`tune` と `holdout_validation` は対局単位で重複しない。全2211の値は記述用に併記するが、境界選択には使わない。
- 固定探索の anytime 基準は Eval-2 と同じ `ResponsePolicy`: 6.5秒は `target_ns=7.0s, new_depth_margin=1.0s, stop_margin=0.5s, max_depth=6, research_depth='time', limit_ns=6.5e9`、9.0秒は `target_ns=9.5s, new_depth_margin=1.0s, stop_margin=0.5s, max_depth=6, research_depth='time', limit_ns=None`。
- 対局は `benchmark_sets/phase0/development.json` から既存 seed `20261224`・20開局選択の先頭4ペア（8局、先後交換、1 worker）を両時間条件で使う。Eval-2 の原証拠は再利用せず、Eval-3 で新規に対局・保存する。

## 2. 7テーマと候補

| テーマ | 候補ID（予定） | 内容 | 主な比較 |
|---|---|---|---|
| 4.1 index生成費用削減 | `fast_lines`, `fast_rich` | Eval2Model のパターン別ループを、モデル固有の生成関数へ展開し、行・列・斜めの抽出を共有。D4像の不一致バグを回帰テストで防止 | `eval2_lines` / `eval2_rich` と完全一致、µs/eval |
| 4.2 差分更新 | `incremental_lines`, `incremental_rich` | 局面のパターン別 3進indexを保持し、着手で変化したマスの影響パターンだけを更新する研究用実装。全再計算と一致を確認 | 1手更新+参照の費用対全評価。探索統合は費用対効果が登録基準を満たす場合のみ |
| 4.3 段階別ハイブリッド | `hybrid_phase`, `hybrid_blend`, `hybrid_tuned` | L4（序盤）・lines/rich（中盤・終盤）を石数境界または固定重みで混合。境界・重みは `tune` のみで決め、`holdout_validation` で検証 | 単独モデルと教師RMSE/regret/top1、固定D4/D6、時間探索 |
| 4.4 TT再検証 | `tt_s4`（TT-3 `s4` 相当） | 容量262144・packedキー・1-way・always置換・probe/store残り深度2以上・値再利用+Hash Move+反復間再利用を、重い評価器とL4で再比較 | TT無効 vs `tt_s4`。固定D4/D6の値・手・時間、時間探索の完了深度/regret/NPS、安全性 |
| 4.5 パターン削減・軽量化 | `lines_min4`, `lines_nocorner`, `rich_core6`, `rich_nocorner` | 既存学習済み重みからパターン部分集合を射影し、計算量・表容量と品質のトレードオフを測る。軽量基準として `eval1b_l4` も併記 | 容量・µs/eval、教師RMSE/regret/top1、固定探索 |
| 4.6 固定長配列・ビットパッキング | `array_lines`, `array_rich`, `fast_array_lines`, `fast_array_rich` | 参照表を `array('d')` 固定長配列へ置き、メモリと参照速度を測る。抽出のビットパッキングは4.1の生成関数で共有 | tuple/list/array の容量・µs/eval、完全一致 |
| 4.7 量子化・圧縮 | `quant16_lines`, `quant16_rich`, `quant8_lines`, `quant8_rich` | 段階参照表の浮動小数重みを int16/int8 固定小数点へ丸め、表を固定長配列に格納。近似誤差を測定 | 教師指標・`holdout_validation`・容量・µs/eval。採用は精度低下の閾値内のみ |

## 3. Stage と評価指標

### Stage A（評価器内部・表現）

- 2211 validation positions（両手番）と固定 seed の合成盤面2048件で、速度変更候補の出力が元モデルと完全一致（`==`）することを確認する。燃料・記録は `research_data/eval-3-stage-a/`。
- 単体費用は val_200 先頭200局面、各25回の評価を3ラウンド交互順で測り、中央値の µs/eval を報告する。参考として `eval1b_l4` も測る。
- 差分更新は固定対局軌跡から連続する親子局面を抽出し、更新あたり費用と一致を測る。全評価費用に対して更新費用が有利でなければ探索へ組み込まず、その理由を報告する。
- 量子化は同じ2211局面の教師候補手評価で RMSE・平均regret・top1、誤差最大・平均を測る。
- Stage A の昇格条件（速度のみ）: 完全一致かつ µs/eval の中央値が元の85%以下（15%以上短縮）なら高速候補として Stage B/C へ渡す。満たさなくても結果は保存する。

### Stage B（軽量化・ハイブリッド）

- `tune` と `holdout_validation` の教師候補手評価（RMSE、平均regret、top1）を、全候補・射影モデル・ハイブリッドで測る。
- ハイブリッドは `(L4, lines, rich)` の石数境界候補（左境界16〜32の4刻み、右境界36〜56の4刻み、左<右）と固定重み候補（0.5/0.5等）を `tune` の平均regret、同値ならRMSEで順位付けし、最良を `hybrid_tuned` として固定する。`holdout_validation` の結果を見て選択し直さない。
- 固定 D4・D6 を val_200 で実行し、平均完了深度・平均探索時間・ノード・NPS・教師最善手regret・top1を測る。固定深度の値はモデルごとに比較可能とし、同一モデル内では候補選択の一致を確認する。

### Stage C（TT 統合）

- `eval1b_l4`、Stage A/B で選ばれた重い/ハイブリッド候補、必要なら `fast_lines`/`fast_rich` について、TT無効と `tt_s4` を比較する。
- 固定 D4/D6 は val_200、時間探索は val_24（先頭24局面、6.5秒・9.0秒）で実行する。評価値・選択手・合法性・時間超過・メモリを確認する。
- TTが同一設定で明確な安全性違反や時間超過を生む場合、または時間探索の完了深度・regretを悪化させる場合は不採用理由として記録する。重い評価器で TT が有意に良くなるかは記述統計とペア差で示す。

### Stage D（総合検証・開発対局）

- 最終比較対象は `eval1b_l4`（不変基準）と、Stage B/C で最も有望な非L4候補（challenger）の最大2件。固定 D4/D6（val_200）、終盤 oracle（空き8以下）、Game Analysis 回帰（56局面、6.5秒上限）、時間探索 6.5秒・9.0秒（val_48）を実行する。
- 直接開発対局は `challenger` vs `eval1b_l4` を 6.5秒・9.0秒で各4ペア（8局、先後交換、1 worker、1論理コア）行う。両者とも Speed-3 `s5` 相当のオプションと `adap-d3-ekh-m1` を使い、時間条件以外を揃える。TTは Stage C の結論が採用なら challenger のみ、基準は Eval-2 と同じ TT無効を基本として明記する（比較条件を報告）。
- 記録: 勝敗・分、開局ペア単位勝点率、平均石差、先後別、平均/最大 genmove、内部探索時間・完了深度・NPS、不正手・時間超過・異常終了・メモリ（peak working set）。正式独立評価ではないことを明記する。
- Candidate-E 準備候補の選択規則（事前固定）: 非L4 challenger が両時間条件の直接対局で基準に負け越さず（ペア勝点率 >= 0.50）、かつ時間探索の平均regretが両条件で悪化せず安全性違反0なら challenger を準備候補とする。満たさなければ **L4 を変更せず** 準備候補とする。いずれも正式採用・凍結・提出はしない。

## 4. 環境・再現性・証拠

- 実行 Python は `C:\Users\taaai\AppData\Local\Programs\Python\Python313\python.exe`（3.13.5）。Python 3.14 検証は既存 `evaluation_results/worktrees/eval-1/research_data/eval-1/py314/python.exe` を別途使う。
- 重い処理は既存の自律ランナー（`tools.phase7_longrun_os` の lease/identity/child/replace_json と `tools.development_pairs.run_pairs`）で detached 起動し、開始時に checkpoint・log・state を確認する。1ワーカー、1論理コア固定、AC電源、通常優先度を記録する。できる限り他の CPU 処理と並行しない。
- 各 Stage の前に CPU canary、環境（電源・空きメモリ・負荷・時刻）を記録し、結果 JSON に開始/終了状態、source SHA-256、モデル/データ SHA-256、実 argv、完了数、失敗数を保存する。観測タイムアウトだけで再起動しない。
- Stage A〜D の原証拠は `research_data/eval-3-stage-{a,b,c,d}/` に保存し、完了後に inventory SHA-256 を記録する。レポートは `docs/reports/eval_3_final.md`, `eval_3_guide.md`, `eval_3_handoff.md`。`docs/開発計画.md` と `docs/研究ロードマップ.md` を更新する（docs直下は yomiyasu を適用）。
- 変更後は `python -B tools/quality.py`（`PYTHONUTF8=1`、直接 CPython）を実行し、関連テスト・strict mypy・ruff・Full の結果を記録する。未実行・未合格を成功と扱わない。

## 5. 既知の限界（事前に明記）

- 開発対局は各条件4ペア・8局の参考評価であり、正式独立評価の50ペア・100局とは異なる。統計的検出力は低く、結果は今後の正式評価を代替しない。
- 時間探索の局面数も Eval-2 の144より少ない48（Stage C は24）で、環境負荷の影響を完全には除けない。NPS と完了深度を併記し、単一の絶対値だけで強さを断定しない。
- 量子化は値の完全一致を要求せず、精度と費用のトレードオフとして別枠で判定する。
