# Eval-3 最終報告（速度・軽量化・ハイブリッド・TT再検証・Stage A〜D2）

更新日時: 2026-12-28 JST（ブランチ `research/eval-3`、作業場所 `evaluation_results/worktrees/eval-3`）

## 1. 要約

Eval-3は、事前登録 `eval-3-20261227-01`（[eval_3_preregistration.md](eval_3_preregistration.md)）と追補事前登録 `eval-3-20261227-02`（[eval_3_addendum_preregistration.md](eval_3_addendum_preregistration.md)）に従い、7テーマ（4.1〜4.7）をStage A・A2・B・C・D・D2で検証した。全Stageは失敗0で完了し、原証拠のinventory SHA-256を照合済みである。

- **速度だけの変更（4.1・4.6）**: Stage Aで完全一致かつ15%以上短縮の基準を満たしたのは `fast_lines`（比 0.7584）、`fast_array_lines`（0.7811）、`fast_rich`（0.8275）、`fast_array_rich`（0.7491）の4件だった。Stage A2の再計測でも高速性と完全一致を再確認した。`array_lines`・`array_rich` は単独では昇格基準を満たさず、高速版より速度・容量で劣るため採用しなかった。
- **差分更新（4.2）**: 逐次更新+参照は完全一致かつ全評価の約0.17〜0.23倍と有利だったが、兄弟切替は全方式で全評価より遅かった（比 1.41〜2.62）。探索木に着手・巻き戻しフックがないため、探索統合は行わず費用と実装可能性の記録に留めた。
- **段階別ハイブリッド（4.3）**: 教師 `holdout_validation` では `hybrid_blend` がRMSE 6.7319、regret 2.0218、top1 0.5926で最良だった。Stage Dの主判定は通過したが（直接対局のペア勝点率 6.5秒 0.5625、9.0秒 0.5000）、Stage D2の拡張確認（20ペア・40局、val_144）では6.5秒 0.5000、9.0秒 0.4375、時間探索regretも両条件でL4より悪化し、拡張確認の基準を満たさなかった。
- **TT再検証（4.4）**: Stage Cでは重い評価器でもTTの効果は条件により分かれた。`quant8_rich` はval_24の時間探索regretがTT `tt_s4` で両条件改善したが、Stage Dの直接対局9.0秒（0.3750）と時間探索9.0秒regret（0.3125対L4 0.2500）で失敗した。TTは一貫した改善とはならなかった。
- **パターン削減・軽量化（4.5）**: 射影モデルは教師指標・固定探索とも悪化し、採用しなかった。
- **量子化・圧縮（4.7）**: `quant8_rich` は表容量147,987 bytes（元の約3.1%）で教師指標をほぼ維持したが、Stage Dの実戦・時間探索では基準を満たさなかった。
- **Eval-3の結論**: Candidate-E preparation candidate（準備候補）は、追補の拡張確認規則により**未変更の `eval1b_l4`（TT無効）** とする（`fallback_to_unchanged_l4=true`）。`hybrid_blend` はStage D主判定を通過したものの、拡張確認で再現しなかったため準備候補にしない。
- **検証**: Python 3.14.11で全20候補の評価値・12件の固定深度探索結果がPython 3.13.5と完全一致し、実stdin/stdoutプロトコル6ケースが全て成功した。CP932回帰テストも合格した。開発用の対局・探索であり、Candidate-Eの正式独立評価、凍結、採用、提出は行っていない。

---

## 2. 制約・固定資産・原証拠

- 基準コミットは `ae83458`（`research/eval-2` 先端）。`research/eval-3` のworktreeで作業し、Eval-2以前の原証拠・固定資産・正式独立評価データは変更していない。
- 固定資産（教師台帳、L4重み、Eval-2 lines/rich、保護対局一覧、Game Analysis回帰、開発序盤、凍結Candidate-C ZIP）は各Stageの実行前後と検証実行時にSHA-256を照合し、全件が事前登録の値と一致した。
- 全Stageは1論理コア固定（`pinned_cpu_mask=1`）、1ワーカー、AC電源、通常優先度で実行した。開始・終了環境とCPU canaryを証拠JSONへ保存した。
- Stage A〜D2の原証拠inventoryは全件ハッシュ一致を確認した。

| Stage | 実験ID | ファイル数 | combined_sha256 | 結果inventory |
|---|---|---:|---|---|
| A | `eval-3-stage-a-20261227-01` | 5 | `b43b854038cac87078dbe94aef04a820f6142e91563dea069c1cfe52be64f1c7` | [inventory.json](../../research_data/eval-3-stage-a/inventory.json) |
| A2 | `eval-3-stage-a2-20261227-02` | 3 | `afa12b41cd3c2b1cadd964f147721eded5c03a568c1ae48f3db11ba7d0f278f6` | [inventory.json](../../research_data/eval-3-stage-a2/inventory.json) |
| B | `eval-3-stage-b-20261227-01` | 105 | `ae68f235226535d0f31977120d6f3fe9aa466ba6ca5dc662cc7c78b401e482df` | [inventory.json](../../research_data/eval-3-stage-b/inventory.json) |
| C | `eval-3-stage-c-20261227-01` | 50 | `7721428bc2d20178ccc8bf8483996e3b526d8d171bd485eeb4050db0f99f980d` | [inventory.json](../../research_data/eval-3-stage-c/inventory.json) |
| D | `eval-3-stage-d-20261227-01` | 200 | `1b5f194b0c276d1f8004952051e45cb22c4b5dcb23c2620c9edca0abacdbab84` | [inventory.json](../../research_data/eval-3-stage-d/inventory.json) |
| D2 | `eval-3-stage-d2-20261227-02` | 359 | `087a23300154a5ec97a2ab2fc88a617f9019833e2d52ef9789bd35e4e892cfd2` | [inventory.json](../../research_data/eval-3-stage-d2/inventory.json) |

---

## 3. Stage A（評価器内部・表現）とStage A2

実装は [eval_3_model.py](../../reversi_player/eval_3_model.py) に置き、元の [eval_2_model.py](../../reversi_player/eval_2_model.py) は互換性を維持した。

### 3.1 完全一致と単体費用（テーマ4.1・4.6）

Stage Aは4/4タスク完了、失敗0。validation 2211局面（両手番、4422ケース/手番）と固定seed合成盤面2048件（4096ケース/手番）で、高速候補の `leaf`・`masked` 評価値は元モデルと完全一致した（不一致0）。

| 候補 | 元 masked µs/eval | 候補 masked µs/eval | 比（候補/元） | 完全一致 | 判定 |
|---|---:|---:|---:|---|---|
| `fast_lines` | 40.086 | 30.401 | 0.7584 | true | 昇格（15%以上） |
| `fast_array_lines` | 40.086 | 31.311 | 0.7811 | true | 昇格 |
| `fast_rich` | 61.965 | 51.277 | 0.8275 | true | 昇格 |
| `fast_array_rich` | 61.965 | 46.418 | 0.7491 | true | 昇格 |
| `array_lines` | 40.086 | 40.358 | 1.0068 | true | 不採用 |
| `array_rich` | 61.965 | 58.875 | 0.9501 | true | 不採用（5%未満） |

- `fast_array_rich` は `fast_rich` より速く、表容量も1,180,248 bytes（元の4,720,072 bytes）へ削減された。
- `array_lines`・`array_rich` は参照表の固定長配列化だけでは昇格基準を満たさず、`fast_array_lines`・`fast_array_rich` に速度・容量とも劣るため採用しなかった。

### 3.2 量子化（テーマ4.7）

教師候補手評価（validation 2211局面、19,277 actions）の全件指標:

| モデル | 表容量 bytes | RMSE | 平均regret | top1 |
|---|---:|---:|---:|---:|
| `eval2_lines` | 3,856,936 | 7.3765 | 2.4111 | 0.5260 |
| `quant16_lines` | 246,474 | 7.3765 | 2.4098 | 0.5260 |
| `quant8_lines` | 123,357 | 7.3816 | 2.4306 | 0.5256 |
| `eval2_rich` | 4,720,072 | 6.9591 | 2.1859 | 0.5540 |
| `quant16_rich` | 295,734 | 6.9591 | 2.1859 | 0.5540 |
| `quant8_rich` | 147,987 | 6.9710 | 2.1841 | 0.5540 |

`quant16_rich` はRMSE・regret・top1が元と同値、`quant8_rich` は容量を約3.1%へ減らしてRMSE +0.0119、regret −0.0018とほぼ同等だった。量子化は速度だけの完全一致判定の対象外とし、Stage B・C・Dで棋力を別に評価した。

### 3.3 Stage A2（再計測と差分更新、テーマ4.1・4.2）

Stage A2は2/2タスク完了、失敗0。Stage Aと同じ `measure_eval_cost` を再実行し、完全一致候補4件の優位を再確認した（masked µs/eval: `fast_lines` 14.036対元19.242、`fast_array_lines` 14.377、`fast_rich` 19.961対元27.438、`fast_array_rich` 20.160）。この再計測では `array_lines` 18.217、`array_rich` 25.759も元より速かったが、高速版に速度・容量で劣るため採用順位は変わらない。

差分更新の追加確認:

- 固定軌跡236手と分岐列で、即時更新・遅延更新・undo・逆差分の全方式が `Eval2Model` と完全一致した（不一致0）。
- 逐次更新+参照は全評価より有利だった（全評価比: eager 0.183/0.229、lazy 0.169/0.205、lines/rich）。
- 兄弟切替は全方式で全評価より遅かった（全評価比: eager 1.69/1.99、lazy 1.41/1.63、reverse 2.12/2.62。兄弟切替中央値は lines の full 14.57µsに対し eager 24.65µs、lazy 20.52µs、reverse 30.94µs）。
- 逆差分更新は更新単体も全評価より遅かった（比 1.62/1.91）。
- 探索統合の条件は「兄弟切替または逐次更新+参照の比が1.0未満かつ完全一致」だが、兄弟切替が基準を満たさず、`timed_search` の探索木にも着手・巻き戻しフックがない。よって探索統合は見送り、プロトタイプの費用・実装可能性の記録に留めた。

---

## 4. Stage B（軽量化・ハイブリッド・固定探索）

Stage Bは105ファイル、失敗0で完了・照合した。validation 2211局面を対局IDの `SHA-256` 最下位ビットで `tune`（1109局面、777対局）と `holdout_validation`（1102局面、795対局、重複0）に分け、ハイブリッド境界・重みの選択には `tune` だけを使った。

### 4.1 ハイブリッド（テーマ4.3）

43グリッド構成を `tune` の平均regret、同値ならRMSEで順位付けし、`hybrid_tuned` に重み `[0.2, 0.4, 0.4]` を固定した。`holdout_validation` の主な結果:

| 候補 | RMSE | 平均regret | top1 |
|---|---:|---:|---:|
| `hybrid_blend`（重み 1:1:1） | **6.7319** | **2.0218** | **0.5926** |
| `hybrid_tuned`（重み 0.2/0.4/0.4） | 6.7410 | 2.0426 | 0.5826 |
| `hybrid_phase`（境界20/40） | 7.1971 | 2.2377 | 0.5608 |
| `eval2_rich` | 6.8951 | 2.0926 | 0.5817 |
| `eval2_lines` | 7.3344 | 2.3757 | 0.5381 |
| `eval1b_l4` | 8.4428 | 3.0481 | 0.5408 |

`hybrid_blend` は選択に使っていない `holdout_validation` でも教師指標が最良だった。一方、固定D4の平均regretは `hybrid_blend` 0.855（L4 1.100、`eval2_rich` 1.400）と良好だったが、NPSは8,232と重い評価器の費用で低く、固定D6では `hybrid_tuned` 0.840が最良、`hybrid_blend` 0.975、L4 1.005だった。

### 4.2 パターン削減・軽量化（テーマ4.5）

射影モデルは教師指標が悪化した（holdout RMSE / regret / top1）: `lines_min4` 11.5035 / 3.4673 / 0.4601、`lines_nocorner` 9.1555 / 2.8721 / 0.4991、`rich_core6` 10.0303 / 2.6261 / 0.5236、`rich_nocorner` 7.8178 / 2.2051 / 0.5753。固定D4/D6でも `lines_min4`（D4 regret 1.95）や `rich_core6`（1.635）は悪化し、採用しなかった。軽量基準の `eval1b_l4` はD4 regret 1.100、D6 1.005だった。

### 4.3 高速完全一致候補の探索一致

`fast_lines`・`fast_array_lines`・`fast_rich`・`fast_array_rich` は固定D4/D6で元モデルと同じ選択手・同じregret/top1を示し、選択手ハッシュも一致した（高速版12条件すべて一致）。`fixed_depth_repeat_checks` も全件一致した。

---

## 5. Stage C（TT統合：6候補×4スイート×2 TT）

Stage Cは48/48タスク完了、失敗0、timeout 0。候補設定は固定の [candidates.json](../../research_data/eval-3-stage-c/candidates.json)（SHA-256 `019d2660c3df42ca0621c720ed9583cbabe638d28421d1583f5b5fefd9a09bdb`）に保存した。

### 5.1 時間探索（val_24）の結果

| 候補 | 6.5s regret off / tt_s4 | 6.5s 深度 off / tt_s4 | 9.0s regret off / tt_s4 | 9.0s 深度 off / tt_s4 |
|---|---:|---:|---:|---:|
| `eval1b_l4` | 0.1667 / **0.0417** | 7.667 / 8.167 | **0.0833** / 0.2917 | 8.083 / 8.375 |
| `fast_lines` | 0.1250 / 0.1250 | 7.583 / 7.917 | **0.1250** / 0.3750 | 7.750 / 8.250 |
| `fast_array_rich` | 0.3750 / **0.0417** | 7.458 / 7.875 | 0.2917 / 0.3750 | 7.750 / 8.167 |
| `quant8_rich` | 0.4583 / **0.0417** | 7.375 / 7.917 | 0.2917 / **0.1250** | 7.708 / 8.042 |
| `hybrid_tuned` | 0.2083 / 0.2500 | 7.083 / 7.458 | 0.2083 / 0.1667 | 7.292 / 7.708 |
| `hybrid_blend` | 0.2083 / 0.2083 | 7.125 / 7.458 | 0.2083 / 0.2083 | 7.333 / 7.833 |

- TTの効果は条件で逆転した。`quant8_rich` はTTで両条件のregretが改善し、固定D4/D6の選択手もTT無効と完全一致した（regret 1.265 / 0.915）。一方、`eval1b_l4`・`fast_lines` は9.0秒でTTによりregretが悪化した。
- NPSは多くの条件でTTによりわずかに低下した（例: `eval1b_l4` 6.5秒 42,833→42,448、9.0秒 46,415→43,347）。全条件でtimeout（target/limit）0、最大経過9,005ms、ピークメモリ190.7 MiBだった。
- Stage Cの結果に基づき、Stage Dのchallengerは `quant8_rich`（TT `tt_s4`）と `hybrid_blend`（TT無効）を事前固定した。`quant8_rich` は`tt_s4`がval_24で両条件改善したため、`hybrid_blend` はTTによるregret改善がなくNPSがやや低下したためである。

---

## 6. Stage D（総合検証・開発対局）とStage D2（拡張確認）

### 6.1 Stage Dの実行状態

Stage Dは [eval_3_stage_d.py](../../tools/eval_3_stage_d.py) で実行し、最終候補 [finalists.json](../../research_data/eval-3-stage-d/finalists.json) のSHA-256は `6a5ae497f43b6323b2ea400f2ca21265402c9011629ab7722448f4a1e9645bbe`。クリーン実行はPID 17304、検索18タスク、対局4条件、16ペア・32局、失敗0で完了した。全16ペアに `complete.json` があり、`error.json` はない。

- `quant8_rich`（`tt_s4`）: 6.5秒の直接対局は6勝2敗0分、ペア勝点率0.7500、平均石差+3.75、95% CI [0.072, 1.000]。9.0秒は3勝5敗0分、0.3750、−6.25、CI [0.000, 1.000]。時間探索regretは6.5秒0.1875（L4 0.4792）で良いが、9.0秒0.3125（L4 0.2500）で悪化した。主判定は9.0秒の直接対局と時間探索regretの2点で不合格。
- `hybrid_blend`（TT無効）: 6.5秒は4勝3敗1分、0.5625、+4.75、CI [0.000, 1.000]。9.0秒は4勝4敗0分、0.5000、−0.50、CI [0.000, 1.000]。時間探索regretは6.5秒0.1875（L4 0.4792）、9.0秒0.1667（L4 0.2500）。安全性違反0で主判定を通過した。
- 固定D4/D6: `hybrid_blend` はD4 regret 0.855 / top1 0.755、D6 0.975 / 0.725。`quant8_rich` はD4 1.265 / 0.750、D6 0.915 / 0.745。L4はD4 1.100 / 0.710、D6 1.005 / 0.730。
- 終盤oracle（空き8以下、357局面）は3候補ともoracle regret 0.000、top1 1.000。Game Analysis回帰（56局面）はtimeout 0、played move一致率は `eval1b_l4` 0.500、`hybrid_blend` 0.500、`quant8_rich` 0.4821だった。
- 時間・メモリ: 全探索・全対局でtimeout（target超過・外部10秒超過）0、不正手0、異常終了0、非零終了0。探索の最大経過は6.5秒 6,175.4ms、9.0秒 9,041.9ms。ピークworking setは探索134.1MiB、対局は `quant8_rich` 最大110.2MiB、`hybrid_blend` 最大78.7MiB、L4 約35.7MiBだった。内部探索NPSは `hybrid_blend` が6.5秒条件9,932（L4 28,346）、9.0秒5,830（L4 16,296）と低く、評価器費用が探索速度を制約した。

### 6.2 Stage Dの環境要因と無効実行の保全

- 16個の `environment.json` のうち12件に `cpu_unstable`、そのうち2件に `standby_event` が記録された。`hybrid_blend` の6.5秒は4/4ペア、9.0秒は2/4ペアでblockerが付いたが、AC電源・停止理由なし・安全性違反0だった。`cpu_unstable` はCandidate-C/Dの既存方針に合わせて補助診断として扱い、安全性違反やペア除外の根拠にはしなかった。ただしホストのCPU canaryはStage C（約7.7〜8.3ms）より遅く変動が大きかった（Stage D開始23.6ms・終了38.5ms）ため、結果の解釈には環境負荷の影響を含む。
- 無効実行の証拠は保全し、合格実行と区別した: `research_data/eval-3-stage-d-invalid-run1`（起動時モデル一括読込による起動timeout）、`research_data/eval-3-stage-d-invalid-run2`（カスタム対局処理が `evaluate._game_checkpoint` を呼ばず全ペアが `incomplete_pair` になったため中断、探索18チェックポイントと完了1ペアを保存）、`research_data/eval-3-stage-d-invalid-launch1`（finalists.json移動による起動失敗）。クリーン実行では境界チェックポイント統合を修正し、回帰テストを追加した。

### 6.3 Stage D2（拡張確認）

Stage D2は [eval_3_stage_d2.py](../../tools/eval_3_stage_d2.py) で実行し、PID 69472、失敗0で完了した。Stage Dで主判定を通過したchallengerが1件だったため、最有力候補は `hybrid_blend`（TT無効）に固定した。時間探索は `validation[:144]` を6.5秒・9.0秒で新規実行し、直接対局は各条件20ペア・40局（計40ペア・80局）とした。Stage Dの8ペアは、inventoryとscheduleメタデータの照合に合格したため再利用し、残りの32ペアを新規実行した。inventoryは359ファイル、combined_sha256は `087a23300154a5ec97a2ab2fc88a617f9019833e2d52ef9789bd35e4e892cfd2` で照合済み。

| 指標 | `hybrid_blend` | `eval1b_l4` |
|---|---:|---:|
| 拡張直接対局 6.5秒（20ペア・40局） | 19勝19敗2分、勝点率 **0.5000**、平均石差 −2.65、95% CI [0.199, 0.801] | — |
| 拡張直接対局 9.0秒（20ペア・40局） | 17勝22敗1分、勝点率 **0.4375**、平均石差 −3.00、95% CI [0.137, 0.738] | — |
| val_144 時間探索regret 6.5秒 | **0.7153** | **0.5486** |
| val_144 時間探索regret 9.0秒 | **0.5694** | **0.4514** |
| val_144 平均完了深度 6.5秒 / 9.0秒 | 7.215 / 7.104 | 7.688 / 7.931 |
| val_144 NPS 6.5秒 / 9.0秒 | 12,731 / 7,296 | 20,769 / 20,932 |
| 安全性違反（拡張対局・探索） | 0 | 0 |

拡張確認の事前固定基準に対し、`hybrid_blend` は「6.5秒 拡張時間探索regret悪化」「9.0秒 拡張直接対局勝点率0.50未満」「9.0秒 拡張時間探索regret悪化」の3理由で不合格となり、`fallback_to_unchanged_l4=true`、最終準備候補は `eval1b_l4` のままとなった。Stage D2の32個の環境記録のうち22件に `cpu_unstable`、2件に `standby_event` が付き（`hybrid_blend` 6.5秒拡張14/16、9.0秒拡張8/16）、停止理由・安全性違反はなかった。拡張確認は既存8局を含む探索的参考評価であり、正式独立評価を代替しない。

---

## 7. テーマ4.1〜4.7の対応結論

| テーマ | 主な証拠 | 結論 |
|---|---|---|
| 4.1 index生成費用削減 | Stage A/A2高速完全一致 | `fast_lines`・`fast_rich` は15%以上短縮し完全一致。高速完全一致の基盤として有効 |
| 4.2 差分更新 | Stage A/A2 | 逐次更新は有利、兄弟切替は不利。探索統合はフック不在と費用面から見送り |
| 4.3 段階別ハイブリッド | Stage B/C/D/D2 | `hybrid_blend` は教師・固定D4で良好だったが、拡張20ペア・val_144でL4を上回れず準備候補にしない |
| 4.4 TT再検証 | Stage C/D | 重い評価器で条件付き改善はあるが、条件で逆転し一貫した改善なし。`quant8_rich`+TTはStage Dで不合格 |
| 4.5 パターン削減・軽量化 | Stage B | 射影モデルは教師・固定探索とも悪化し不採用 |
| 4.6 固定長配列・ビットパッキング | Stage A/A2/B | `fast_array_*` は完全一致で高速・小容量。`fast_array_rich` は元の約25%容量 |
| 4.7 量子化・圧縮 | Stage A/B/C/D | `quant8_rich` は教師指標を維持し容量約3.1%だが、時間探索・実戦で基準未達 |

---

## 8. Python 3.14互換性・実通信・CP932検証

検証原証拠は [eval-3-validation/inventory.json](../../research_data/eval-3-validation/inventory.json)（16ファイル、combined_sha256 `b3b9fff987247f6b124eeed05a4925fa030a691c162720742be53f0d06e84e18`）に保存した。一時検証スクリプト3件のSHA-256もinventoryへ記録している。

- **バージョン**: Python 3.13.5（メイン）と Python 3.14.11（既存embeddable環境 `../eval-1/research_data/eval-1/py314/python.exe`）。検証プロセスは1論理コア固定し、第3者モジュールは使用しなかった。
- **モデル出力・固定探索一致**（[py314_parity_compare.json](../../research_data/eval-3-validation/py314_parity_compare.json)）: 20候補（L4、Eval-2 lines/rich、高速完全一致候補、array、量子化、ハイブリッド）について、48合成盤面×両手番の `leaf`・`masked` 評価値（各候補96ケース×2種、合計3,840値）が完全一致した（不一致0、value_hashes_equal=true）。固定深度探索12ケース（`eval1b_l4`、`hybrid_blend`、`quant8_rich`、`fast_lines` の3局面）も手・評価値・完了深度・ノード数・葉数・cutoffなど全項目一致した。
- **実stdin/stdoutプロトコル**（[py314_protocol.json](../../research_data/eval-3-validation/py314_protocol.json)）: Python 3.14.11で `reversi.py` 直接起動と、Stage Dラッパー5件（L4 6.5秒/9.0秒、`hybrid_blend` 6.5秒/9.0秒、`quant8_rich` 6.5秒）を実通信で確認した。全6ケースで `name`（`ranger`）、`showboard`（8行）、`ask`/`play`（`OK`）、`genmove`（合法手1行）、`result`（`NG`）、`quit`（終了コード0）が正しく応答した。起動0.87〜2.54秒、genmoveは6.176〜6.179秒（6.5秒条件）および9.002〜9.003秒（9.0秒条件）、ピークworking setは28.82〜80.64MiBだった。
- **CP932回帰**（[cp932_regression.json](../../research_data/eval-3-validation/cp932_regression.json)）: `tests/test_quality.py::test_decode_windows_cli_output_handles_cp932_and_utf8` が1 passed（終了コード0）。
- **注意**: 検証はWindows上の既存Python 3.14環境であり、提出サーバー実機（Linux/Docker）での計測ではない。また、Stage D/D2の原証拠取得後にEval-3の12ファイルへRuff整形を適用した。整形は意味的変更を含まないが、Stage D/D2の `sources` に記録したSHA-256は現在の整形後ソースと異なる場合がある。検証inventoryのハッシュは整形後のソースで取得した。

---

## 9. 品質ゲート

- 初回のQuality Fullは、Ruff format対象12ファイルの未整形と、worktree内に残っていた作業用スクラッチ・Eval-2報告リンク先証拠の欠落により不合格となった。この失敗証拠は `evaluation_results/quality-f47579b0482c47f7b9f38f06a5133d89/` に保全し、合格として扱わない。
- その後、Eval-3の12ファイルをRuffで整形し、スクラッチをリポジトリ外へ退避し、Eval-2報告が参照する原証拠2件をEval-2 worktreeからバイト一致でコピーし、Eval-3モジュールを `pyproject.toml` のstrict mypy対象へ追加した。
- 最終変更後のQuality Full（[quality.json](../../evaluation_results/quality-93b8814c4358447ba41f8a7bf825279b/quality.json)）は全工程PASSした（`pytest` 2,922 passed、3,204.46秒、environment・model・typing_scope・dependencies・lint・format・typing（strict mypy）・pytest・smoke・snapshot・evidence）。その後、本報告と引き継ぎ書へ証拠パスを追記しただけの差分に対して `test_documentation_file_links_resolve` を再実行し、1 passedを確認した。

---

## 10. 限界と未実施事項

- Stage D/D2の直接対局は開発用の参考評価（Stage D 4ペア・8局/条件、Stage D2 20ペア・40局/条件で既存8局を再利用）であり、正式独立評価の50ペア・100局ではない。Stage D2の拡張確認も探索的であり、結果の統計的検出力は限られる。
- 時間探索はStage D val_48、Stage D2 val_144であり、Eval-2以前の Stage B より環境要因の影響を受けた。CPU canaryの変動と環境blockerを併記したが、完全には統制できていない。
- Candidate-E準備候補は未変更の `eval1b_l4`（TT無効）とし、Candidate-Eの正式独立評価、凍結、採用、提出は行っていない。`hybrid_blend` は準備候補に採用しない。
- `main` への統合、push、Book-1以降の研究は行っていない。
