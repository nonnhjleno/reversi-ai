# Eval-3 追補事前登録（速度判定・差分更新の追加確認・拡張検証）

- 実験ID: `eval-3-20261227-02`（追補。元登録 `eval-3-20261227-01` は変更しない）
- 元登録: `docs/reports/eval_3_preregistration.md`（2026-12-27 JST）
- 登録日: 2026-12-27（JST）。本追補を保存した後に Stage A2・Stage C 本計測・Stage D・Stage D2 を実行する。
- 対象状態: Stage A と Stage B は元登録の条件で完了済み。これらの原証拠、固定資産、分割、元登録の主判定（15%以上で高速候補へ昇格、Stage D は各時間条件4ペア・8局、時間探索 val_48）は変更しない。
- 制約: 元登録と同じ。Eval-2 以前の原証拠・固定資産・正式独立評価データを変更しない。`main` へ統合せず push しない。Candidate-C を変更しない。Candidate-E の正式100局評価、凍結、採用、提出、Book-1+ は行わない。7テーマ（4.1〜4.7）を省略・並べ替えず、追補の結果も各テーマへ対応付ける。

## 1. 速度だけの変更の段階判定

元登録の「完全一致かつ µs/eval 中央値が元の85%以下（15%以上短縮）を Stage B/C へ渡す」を主判定として維持する。追補では、既存 Stage A 原証拠（`research_data/eval-3-stage-a/stage_a.json`）の完全一致候補を次の段階で解釈する。

| 候補 | 元 masked µs/eval | 候補 masked µs/eval | 比（候補/元） | 短縮率 | 完全一致 | 追補での扱い |
|---|---:|---:|---:|---:|---|---|
| `fast_lines` | 40.086 | 30.401 | 0.7584 | 24.16% | true | 優先統合候補（15%以上） |
| `fast_array_lines` | 40.086 | 31.311 | 0.7811 | 21.89% | true | 優先統合候補（15%以上） |
| `fast_rich` | 61.965 | 51.277 | 0.8275 | 17.25% | true | 優先統合候補（15%以上） |
| `fast_array_rich` | 61.965 | 46.418 | 0.7491 | 25.09% | true | 優先統合候補（15%以上） |
| `array_lines` | 40.086 | 40.358 | 1.0068 | -0.68% | true | 高速化なし。不採用 |
| `array_rich` | 61.965 | 58.875 | 0.9501 | 4.99% | true | 5%未満。かつ `fast_array_rich` に速度・容量とも劣るため不採用 |

追補の基準:

- 5%以上短縮（比 0.95 以下）かつ完全一致なら優先統合候補とする。
- 2〜5%短縮（0.95 より大きく 0.98 以下）かつ完全一致なら、同一条件の再計測で再現性があれば検討対象とする。
- 2%未満（比 0.98 より大きい）でも、再現性があり実装が単純なら検討対象とする。
- 再現性確認は Stage A2 で Stage A と同じ `measure_eval_cost`（val_200、25回、3ラウンド交互順、masked µs/eval 中央値）を再実行して行う。元登録の Stage A/B 判定や完了済み結果は書き換えない。
- 値が変わる量子化・ハイブリッドはこの速度判定の対象外とし、教師指標・探索・時間探索・対局で別に評価する。

## 2. 差分更新の追加確認（Stage A2）

Stage A の cold reset 方式に加え、次の単純な方式の実装可能性と費用を `research_data/eval-3-stage-a2/` で確認する。

- 逆差分更新: 子へ `update` した後、親盤面を渡す `update(parent)` で巻き戻す方式。追加APIなしで成立するか、完全一致と費用を測る。
- 巻き戻しスタック: `IncrementalPatternModel(keep_history=True)` の更新前索引・盤面をスタックに保存し、`undo()` で復元する方式。同じ親から別の子へ進む兄弟切替（`undo` + `update(sibling)` + 参照）の費用を測る。
- 遅延更新: `IncrementalPatternModel(lazy=True)` で更新時は3進indexと未反映D4像集合だけを更新し、評価時に必要な段階の寄与だけを表から再読込する方式。更新+参照の費用を測る。
- 完全一致は Stage A と同じ固定軌跡（`trajectory_steps(seed=20261227, games=4)` の236手）と、親→子→孫→巻き戻し→別の子の分岐列で両手番・値・葉値を `Eval2Model` と `==` で確認する。
- 費用は同じ軌跡グループで `full_black_value`（元評価器）、既存の即時更新+参照、逆差分更新、遅延更新+参照、undo、兄弟切替を中央値 µs で比較する。
- 探索統合の判断: 兄弟切替または逐次更新+参照の中央値が全評価の中央値より小さく（比 < 1.0）、かつ完全一致する場合に限り探索統合を検討する。満たさなければ統合しない。満たしても、`timed_search` の探索木へ状態付き評価器を組み込むには着手・巻き戻しフックと既存のTT・順序付け・時間契約の再検証が必要であり、本追補では原則としてプロトタイプの費用・実装可能性の記録までとし、統合しない場合は理由を残す。効果がない方式を無理に統合しない。

## 3. Stage C 候補の固定（追補時点で確定）

Stage B 完了済み原証拠に基づき、Stage C の候補を次に固定する。Stage B の結果を見直して追加のグリッド探索や選択変更は行わない。

- 候補（6件）: `eval1b_l4`（不変基準）、`fast_lines`（4.1の高速完全一致・lines代表）、`fast_array_rich`（4.1+4.6の高速完全一致・rich最速）、`quant8_rich`（4.7の軽量圧縮で教師指標の低下が小さい代表）、`hybrid_tuned`（4.3の tune 選択）、`hybrid_blend`（4.3の固定等重み基準。 holdout 教師指標が良く固定D4でも良好だが、選択には使わず記述比較対象として含める）。
- TT条件: `off` と `tt_s4`（元登録と同じ TT-3 s4 相当引数）。
- スイート: 元登録どおり `fixed_d4`・`fixed_d6`（val_200）、`timed_6_5s`・`timed_9_0s`（val_24）。候補×スイート×TTをすべて実行し、TT無効対 `tt_s4` の選択手一致・regret・平均完了深度・NPS・平均/最大時間・timeout・ピークメモリを保存する。
- 設定は `research_data/eval-3-stage-c/candidates.json` に保存し SHA-256 を記録する。

## 4. Stage D 主検証と Stage D2 拡張検証

- Stage D 主検証は元登録どおり。最終比較は `eval1b_l4`（TT無効）と Stage B/C で選んだ非L4 challenger 最大2件、固定 D4/D6（val_200）、終盤oracle（空き8以下）、Game Analysis 回帰（56局面）、時間探索 6.5秒・9.0秒（val_48）、直接対局は各時間条件4ペア（8局、先後交換、1 worker）。challenger の TT は Stage C の結論が採用なら challenger のみ有効、基準は TT無効とする。
- Stage D の主判定規則は元登録のまま: 非L4 challenger が両時間条件の直接対局でペア勝点率 >= 0.50、時間探索の平均regretが両条件で L4 以下、安全性違反0なら準備候補。満たさなければ未変更 L4。
- Stage D2 拡張確認は、Stage D の challengers のうち主判定を通過した候補が1件ならその候補、2件なら平均ペア勝点率が高い候補（同率なら平均時間regretが低い候補、なお同率なら候補ID辞書順）を「最有力候補」として1件選ぶ。通過者がいない場合は、平均ペア勝点率が最も高い非L4 challenger を同じ同率規則で1件選び、記述用に拡張確認する（この場合も準備候補は未変更 L4 のまま）。
- 最有力候補と `eval1b_l4` について、次を追加実行する。
  - 時間探索を各時間条件144局面以上（`validation[:144]`）へ拡張し、6.5秒・9.0秒を新規に実行する。challenger は Stage D と同じ TT 条件、`eval1b_l4` は TT無効。既存 Stage D の val_48 は書き換えず、独立した原証拠として保存する。
  - 直接開発対局を各時間条件20ペア（40局、先後交換）へ拡張する。開局は `benchmark_sets/phase0/development.json` から seed `20261224` の20開局選択の先頭20ペア、seed 式は Stage D と同じ `20261224*100 + pair_index*4 + leg*2`、ラッパーと `adap-d3-ekh-m1`・Speed-3 `s5`・時間条件・TT条件は Stage D と同じにする。
  - 既存の Stage D 4ペア（pair_index 0〜3、8局）は、Stage D の完了 evidence が `development_pairs` の inventory 照合に合格し、schedule の candidates/time/tt/openings_sha256/selection_hash/pairs が Stage D2 の固定条件と一致する場合に限り拡張集計へ含める。一致しない、または検証不能なら Stage D2 で20ペアすべてを新規実行する。新規分は pair_index 4〜19 を `research_data/eval-3-stage-d2/matches/{cid}__{tag}-ext/` に保存する。
  - 拡張集計は20ペア・40局のペア勝点率（各ペア2局の平均、勝1・引分0.5・負0）、勝敗・引分、平均石差、先後別、平均/最大 genmove、内部探索時間・平均深度・NPS、不正手・異常終了・非零終了・外部10秒超過・ターゲット超過、ピークメモリを保存する。元の4ペア集計と拡張20ペア集計は別々に併記する。
- 拡張確認の判定規則（事前固定）: 最終的な Eval-3 候補E準備推奨を非L4 challenger にするには、元登録 Stage D の主判定合格に加え、拡張確認でも (a) 両時間条件の20ペア・40局のペア勝点率 >= 0.50、(b) 両時間条件の val_144 時間探索の平均regretが L4 以下、(c) 拡張対局・拡張探索の安全性違反（不正手、異常終了、非零終了、外部10秒超過、探索の limit/target 超過）が0、をすべて満たす必要がある。満たさなければ未変更 `eval1b_l4` を準備候補とする。拡張結果は既存8局の再利用を含み得る探索的な参考確認であり、正式独立評価（50ペア・100局）の代替ではない。
- ハイブリッド評価では教師精度だけで順位を決めず、Stage B の単体費用・固定探索、Stage C の TT別時間探索、Stage D/D2 の時間制限下の着手品質・regret・平均/最大時間・NPS・メモリ・直接対局を併記する。

## 5. 証拠・環境・既知の限界

- 環境・再現性・保全は元登録と同じ: メイン Python 3.13.5、1論理コア固定、1ワーカー、AC電源、通常優先度、CPU canary、環境サンプル、source/asset SHA-256、detached 実行（`tools.phase7_longrun_os` と `tools.development_pairs.run_pairs`）、途中再開可能なチェックポイント、完了後 inventory SHA-256。重い処理の実行中は対象 source を変更せず、他の高負荷処理を並行しない。
- 追加原証拠は `research_data/eval-3-stage-a2/`、`research_data/eval-3-stage-c/`、`research_data/eval-3-stage-d/`、`research_data/eval-3-stage-d2/` に保存し、各 `inventory.json` の combined_sha256 を報告へ記録する。既存の Stage A/B 原証拠と inventory は変更しない。
- 既知の限界: 拡張対局20ペア・40局も正式独立評価の50ペア・100局より小さく、既存8局を含むため探索的である。NPS・完了深度・regret・対局結果は環境負荷の影響を完全には除けない。量子化・ハイブリッドは完全一致を要求しない。本追補でも Candidate-E の正式評価・凍結・採用・提出は行わない。
