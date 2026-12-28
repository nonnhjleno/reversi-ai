# Eval-3 引き継ぎ（完了・Eval-4以降へ）

更新日時: 2026-12-28 JST（ブランチ `research/eval-3`、作業場所 `evaluation_results/worktrees/eval-3`）

## 1. 遵守状況と固定資産保護

- 事前登録 `eval-3-20261227-01` と追補 `eval-3-20261227-02` の条件でStage A・A2・B・C・D・D2を完了した。元登録は変更していない。
- 固定資産（教師台帳、L4重み、Eval-2 lines/rich、保護対局一覧、Game Analysis回帰、開発序盤、凍結Candidate-C ZIP）はSHA-256を再照合し、事前登録値と一致した。
- Eval-2以前の原証拠・固定資産・正式独立評価データは変更していない。Candidate-Cも変更していない。
- `main` への統合、push、Candidate-Eの正式独立評価・凍結・採用・提出、Book-1以降は行っていない。

## 2. 完了済み工程と結果

- **Stage A**（`eval-3-stage-a-20261227-01`、4/4、失敗0）: validation 2211局面と合成盤面2048件で完全一致。高速完全一致4件を15%以上短縮で昇格（`fast_lines` 0.7584、`fast_array_lines` 0.7811、`fast_rich` 0.8275、`fast_array_rich` 0.7491）。`array_lines`・`array_rich` は不採用。量子化は `quant8_rich` が容量147,987 bytesでRMSE 6.9710、regret 2.1841、top1 0.5540。
- **Stage A2**（`eval-3-stage-a2-20261227-02`、2/2、失敗0）: 高速候補の完全一致と優位を再確認。差分更新は逐次更新+参照が全評価比0.17〜0.23で有利、兄弟切替は1.41〜2.62で不利、逆差分は1.62〜1.91で不利。探索フック不在と費用面から探索統合は見送った。
- **Stage B**（`eval-3-stage-b-20261227-01`、105ファイル、失敗0）: `holdout_validation` で `hybrid_blend` がRMSE 6.7319、regret 2.0218、top1 0.5926で最良。射影モデルは悪化し不採用。
- **Stage C**（`eval-3-stage-c-20261227-01`、48/48、失敗0、timeout 0）: 6候補×4スイート×TT無効/`tt_s4`。`quant8_rich` はTTでval_24時間探索regretが両条件改善したが、`eval1b_l4`・`fast_lines` は9.0秒で悪化した。TTは条件依存。
- **Stage D**（`eval-3-stage-d-20261227-01`、PID 17304、失敗0）: `quant8_rich`（TT `tt_s4`）は9.0秒直接対局0.3750、時間探索regret0.3125（L4 0.2500）で不合格。`hybrid_blend`（TT無効）は6.5秒直接0.5625、9.0秒0.5000、時間探索regret 0.1875/0.1667（L4 0.4792/0.2500）、安全性違反0で主判定を通過し、準備候補とした。
- **Stage D2**（`eval-3-stage-d2-20261227-02`、PID 69472、失敗0、359ファイル照合済み）: `hybrid_blend` を拡張確認。20ペア・40局の勝点率は6.5秒0.5000、9.0秒0.4375、val_144時間探索regretは0.7153/0.5694（L4 0.5486/0.4514）で、事前固定の拡張基準を満たさなかった。**最終的なCandidate-E準備候補は未変更の `eval1b_l4`（TT無効）**、`fallback_to_unchanged_l4=true`。

原証拠inventoryのcombined_sha256:

| Stage | ファイル数 | combined_sha256 |
|---|---:|---|
| A | 5 | `b43b854038cac87078dbe94aef04a820f6142e91563dea069c1cfe52be64f1c7` |
| A2 | 3 | `afa12b41cd3c2b1cadd964f147721eded5c03a568c1ae48f3db11ba7d0f278f6` |
| B | 105 | `ae68f235226535d0f31977120d6f3fe9aa466ba6ca5dc662cc7c78b401e482df` |
| C | 50 | `7721428bc2d20178ccc8bf8483996e3b526d8d171bd485eeb4050db0f99f980d` |
| D | 200 | `1b5f194b0c276d1f8004952051e45cb22c4b5dcb23c2620c9edca0abacdbab84` |
| D2 | 359 | `087a23300154a5ec97a2ab2fc88a617f9019833e2d52ef9789bd35e4e892cfd2` |

## 3. 環境・無効実行・整形の注意

- Stage Dは16環境記録中12件に `cpu_unstable`（うち2件 `standby_event`）、Stage D2は32件中22件に `cpu_unstable`（うち2件 `standby_event`）が付いた。AC電源・停止理由なし・安全性違反0。既存方針に従い安全性違反とはせず補助診断として記録したが、結果の解釈ではCPU canaryの変動と環境負荷を考慮する必要がある。
- 無効実行は合格実行と分けて保全した: `research_data/eval-3-stage-a2-invalid-run1`、`research_data/eval-3-stage-d-invalid-run1`（起動timeout）、`research_data/eval-3-stage-d-invalid-run2`（対局境界チェックポイント未統合で `incomplete_pair`）、`research_data/eval-3-stage-d-invalid-launch1`（finalists.json欠落）。Stage Dクリーン実行では修正と回帰テストを追加した。
- Stage D/D2原証拠取得後にEval-3の12ファイルをRuffで整形した。意味的変更はないが、Stage D/D2の `sources` に記録したSHA-256は現在の整形後ソースと異なる場合がある。検証inventoryは整形後ソースで取得した。

## 4. Python 3.14・CP932・品質ゲート

- Python 3.14.11で20候補の評価値3,840値と固定深度探索12ケースがPython 3.13.5と完全一致した。実通信6ケース（`reversi.py` 直接、L4 6.5秒/9.0秒、`hybrid_blend` 6.5秒/9.0秒、`quant8_rich` 6.5秒）は全応答・合法性・終了コード0を確認し、起動0.87〜2.54秒、genmove 6.176〜9.003秒、ピーク28.82〜80.64MiBだった。検証inventory combined_sha256は `b3b9fff987247f6b124eeed05a4925fa030a691c162720742be53f0d06e84e18`。
- CP932回帰テスト `test_decode_windows_cli_output_handles_cp932_and_utf8` は1 passed。
- 初回Quality Full失敗証拠は `evaluation_results/quality-f47579b0482c47f7b9f38f06a5133d89/` に保全し、合格扱いしていない。最終変更後のQuality Full（[quality.json](../../evaluation_results/quality-93b8814c4358447ba41f8a7bf825279b/quality.json)）は全工程PASSした（`pytest` 2,922 passed、3,204.46秒）。証拠パス追記後の差分に対して `test_documentation_file_links_resolve` が1 passedであることを確認した。

## 5. 残る作業・引き継ぎ事項

- 正式独立評価（50ペア・100局）、Candidate-Eの凍結・採用・提出は未実施。Eval-3の準備候補は未変更の `eval1b_l4` であり、`hybrid_blend` は準備候補に採用しない。
- 提出サーバー実機（Linux/Docker）でのPython 3.14・時間・メモリ計測は未実施。
- Eval-4以降へ引き継ぐ知見: 高速完全一致評価器は探索速度改善に有効、差分更新は探索木の着手・巻き戻しフックと状態管理がなければ費用面で不利、`hybrid_blend` は教師・固定D4では良好でも拡張時間探索・直接対局でL4を上回らなかった、TTは評価器費用と時間条件に依存するため条件別評価が必要。
- 詳細結果は [eval_3_final.md](eval_3_final.md)、再実行手順は [eval_3_guide.md](eval_3_guide.md) を参照する。
