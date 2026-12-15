# Search Quality準備状況

2026-12-15時点で、参照値付き局面ベンチマークとManual MTの探索品質評価を一つの研究として準備している。本番96局面の参照値生成、固定深度測定、時間別測定は開始していない。

## 基準構成

比較対象は `baselines/manual_mt_v1/manifest.json` の凍結資産である。高速化済みBitboard、Manual固定係数W0 `(100, 32, 5, -6, 25, -35, -12, 0)`、Alpha-Beta、時間優先型反復深化、Static Move Ordering、TT無効を維持する。時間別測定は0.5秒、2秒、6.5秒で各2反復を独立実行する。Candidate-Bのheld-out序盤と旧Fの資産は変更・再利用しない。

## 実装した診断部品

`tools/search_quality.py` に、全合法手を個別rootとして固定深度探索する処理、時間予算別のMT探索、独立refereeで盤面更新する終盤完全読み、Best Move Accuracy・Top-k Hit/Recall・Regret・WDL Lossの基礎集計を追加した。D8は固定W0に基づく推定値とし、終盤完全読みの確定石差とは別尺度として扱う。

`reversi_player/timed_search.py` に、要求時だけroot着手別の深度・時間・node/leaf数・値・Alpha-Beta boundを取得する診断traceを追加した。通常の探索呼出しはtraceを渡さないため、採用構成の設定・返却値は変えない。

## 局面監査の入力復旧

授業用フォルダを基準に、Phase 10-Bの独立序盤50ファイルを `evaluation_results/ag/evaluation_results/b10/io/`、Phase 10-Cの独立序盤50ファイルを `evaluation_results/ag/evaluation_results/c10/i0/` で確認した。Phase 6.5の凍結testは `evaluation_results/phase6-5-supervised-20261118/dataset-final/test.jsonl` にある。凍結testの10,241棋譜とSHA-256は登録記録に一致した。

`tools.phase11_data._protected` を元の保存先に対して実行した。入力102件のSHA-256と件数、D4正規化後の558,088キーがPhase 11の保存済みmanifestに一致した。Phase 6.5およびPhase 11のtrain・validation・testと、Phase 11の過去学習監査で参照したPhase 7の棋譜も既存のハッシュと照合した。照合結果はmain worktreeの `evaluation_results/search-quality/recovery-20261215/historical-inputs.json` に保存した。SHA-256は `c470a16883b88b16e84a355b25c0c80e1ac5732ece11557966b57a28bcc64ceb`。

この照合は監査に使う原本の確認である。Search Qualityの新規局面の生成とD4突合は未実施で、既存の評価集合や過去学習監査の範囲外にある自己対戦棋譜も、局面を固定する前に監査対象へ含める。

## 検証状況

採用済み `manual_mt_v1` の13資産は凍結manifestのSHA-256と一致した。前回Fullのformat失敗は3ファイルの整形漏れだったため修正した。CPython 3.13.5で新規回帰4件、lint、format、mypy strictが通過し、前回異常終了したWindows子プロセスの16ケースを含む関連テスト53件も通過した。2026-12-15の品質Full `quality-b2b4158c504d4e3ca02c447ca323d4cb` は全pytestを878.28秒、独立smokeを8.38秒で実行し、全段階PASSした。再実行時は子プロセス異常終了が再発しなかった。前回異常終了の原因そのものは特定していない。

## 次の再開手順

1. 復旧した証拠一覧を使い、既存のベンチマーク、評価集合、教師棋譜の監査対象を確定する。保存済み棋譜とD4 orbit台帳の確認範囲を記録する。
2. 規定の96局面を生成し、D4重複と近接局面、対局単位の分割を監査する。通過した開発72局面・独立24局面と抽出seedを事前登録する。
3. 参照値の生成から品質集計までをつなぎ、独立24局面の保存先を開発用と分ける。
4. 別のSmoke集合で保存・停止・再開・再集計を検証し、必要な変更を揃えてから品質Fullを実施する。本番campaignの実行は利用者が行う。
