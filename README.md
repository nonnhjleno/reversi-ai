# リバーシAI開発

大学の演習課題として、既存のリバーシプログラムを検証・評価しながらAIを改良するプロジェクトです。

## 最初に読む資料

| 目的 | 資料 |
|---|---|
| エージェントの作業手順 | [AGENTS.md](AGENTS.md) |
| 授業のコマンド・盤面・時間制限 | [課題仕様](docs/プログラム開発方法.md) |
| 開発の順序・完了条件 | [開発計画](docs/開発計画.md) |
| Phase 2の設計・実装契約 | [盤面評価・契約・テスト・比較条件](docs/phase2_design.md) |
| Phase 3の探索契約と実行結果 | [Minimax設計](docs/phase3_design.md)・[実装・評価記録](docs/reports/20261106_phase3_implementation.md) |
| Phase 4のAlpha-Beta・実AI計測 | [設計と計数契約](docs/phase4_design.md)・[実装・評価記録](docs/reports/20261107_phase4_implementation.md) |
| Phase 5の時間制御・安全応答・固定探索相手 | [実装設計](docs/phase5_design.md)・[実装記録](docs/reports/20261108_phase5_implementation.md)・[search_v1](baselines/search_v1/README.md) |
| Phase 5最終レビュー・Phase 6への引き継ぎ | [調査・最小修正・検証結果](docs/reports/20261109_phase5_review.md) |
| Phase 6のn-tuple推論と学習用契約 | [推論設計](docs/phase6_design.md)・[実装・検証報告](docs/reports/20261118_phase6_ntuple.md) |
| Phase 6.5の棋譜監査と教師あり学習 | [設計](docs/phase6_5_design.md)・[監査・実験報告](docs/reports/20261118_phase65_supervised.md) |
| Phase 7の自己対戦TD(0)と固定相手比較 | [設計](docs/phase7_design.md)・[実装・比較報告](docs/reports/20261120_phase7_td0.md) |
| Phase 7.1の長期自己対戦 | [Windows操作説明書](docs/phase7_longrun_user_guide.md)・[設計](docs/phase7_longrun_design.md)・[10万局の実行報告](docs/reports/20261120_phase7_longrun_100k_results.md) |
| Phase 7.2のZero-TD 50万局実験 | [Windows操作説明書](docs/phase7_zero_500k_user_guide.md)・[自動化の検証](docs/reports/20261121_phase7_zero_500k_automation.md)・[50万局の実行結果](docs/reports/20261124_phase7_zero_500k_results.md) |
| 提出ZIP・復旧・後日の実機試行 | [ZIP形式・提出物](docs/提出パッケージ.md)・[実機試行と復旧](docs/reports/20261108_phase5_server_trials.md) |
| 今後の研究方針・ロードマップ | [研究ロードマップ](docs/研究ロードマップ.md) |
| 新しい提出環境の仕様と制限 | [提出環境](docs/提出環境.md) |
| テスト・品質ゲート・対戦評価・GUIの操作 | [ハーネス](docs/ハーネス.md) |
| 現行の責務・依存・データフロー・状態 | [アーキテクチャ](docs/harness_architecture.md) |
| 現行の識別子・予算・時計・正式評価資格 | [データ契約](docs/harness_contracts.md) |
| strict範囲・移行方針・実行証拠 | [品質進捗](docs/QUALITY_PROGRESS.md)、[停止事項](docs/QUALITY_BLOCKERS.md) |
| 未実装のAI設計・強化案 | [AI分離設計](docs/リバーシAI分離設計.md)、[強化方針](docs/強化方針.md) |
| 開発支援AIの運用方針 | [AIモデル運用方針](docs/AIモデル運用方針.md) |
| 授業の記録 | [先生からのメモ](docs/先生からのメモ/) |

## 実行の入口

コマンドはすべてリポジトリのルートで実行します。品質ゲートの対応環境は、直接インストールしたCPython 3.13.5 / Windowsです。準備・制約・結果の読み方は[操作手順](docs/ハーネス.md)を参照してください。

```powershell
python -m pip install -r requirements-dev.txt
python -B tools/quality.py
```

品質ゲートはstrict対象26ファイル、全pytest、独立smoke、対象moduleの登録漏れ検査などのFull必須11工程を実行し、新しい`evaluation_results/quality-UUID/`へ検証証拠を保存します。正規のstrict一覧は`pyproject.toml`を参照してください。品質ゲートの成功は、AIの正式評価資格や棋力向上の証明ではありません。配布GUIの`web.py`は意図的なstrict対象外ですが、既存Lint・GUI関連テストは維持します。

GUIだけを起動する場合:

```powershell
python reversi_player/web.py
```

起動後にブラウザで`http://localhost:8888/`を開きます。

Phase 6を試す場合は、Windowsでモデルを新規生成し、その絶対パスを指定します。

```powershell
python -B -m experiments.phase6_ntuple evaluation_results/phase6-local
$env:REVERSI_NTUPLE_MODEL = (Resolve-Path evaluation_results/phase6-local/untrained-zero.json).Path
python -B reversi_player/phase6_player.py
```

同じ設定で `python -B reversi_player/web.py` を起動すると、GUIでPhase 6を使用できます。通常のGUIへ戻すには環境変数を削除します。

## 資料の配置

- ルートには入口の`README.md`と作業指示の`AGENTS.md`を置きます。その他の管理対象Markdownは`docs/`に集約しています。
- [docs/reports/](docs/reports/)は実行報告、[docs/archive/](docs/archive/)は旧計画・監査・整理前の本文です。過去の成功件数や「未実装」を現在の状態へ読み替えません。
- 文書内のMarkdownリンクはその文書からの相対パス、実行コマンドとコードのパスは原則ルート基準です。資料の移動はルートからの実行方法を変えません。
- 履歴本文・保存済み評価データ内のパスやhashは当時の記録として保持し、資料移動に合わせて書き換えません。履歴Markdownのリンク先だけは新しい配置へ追従しています。
