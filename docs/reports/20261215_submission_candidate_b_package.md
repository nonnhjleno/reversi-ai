# Submission Candidate-B 最終監査・提出パッケージ

## 正式評価と採用

実験 `20261214-02` は事前登録済みの時間制限付きconfirmatory評価として成立し、正式評価資格を満たす。候補F・MTの固定、50序盤ペアの未使用・抽出、先後交換と100局coverage、独立referee、棋譜・通信・期限・ソース検証、環境・再試行規則、原証拠と統計解析を登録契約および保存証拠から監査した。50/50ペア、100/100局が対象で、初回試行がすべて適格、再試行0、環境異常0。CPU比1.20超過は30/50ペアだが事前登録どおり診断指標であり、資格失格には用いない。

「独立評価への進出可」は旧開発評価用の判定ラベルであり、今回のCandidate-Bが未完了または未資格という意味ではない。序盤ID補完は登録データからの決定論的な診断欄補完で、原証拠・採点対象・成績・判定条件を変更していない。

原証拠からの再構築結果は72勝25敗3分、勝ち点率73.50%（ペア単位bootstrap 95% CI 66.00–81.00%）、平均石差+16.21（95% CI +12.27–+20.21）。黒番36勝14敗、白番36勝11敗3分。F/MTとも7秒目標超過0、通信・証拠検証100/100通過。全ての登録採用条件を満たしたため、Manual MTを正式採用した。再構築検証JSONは `evaluation_results/submission-b/20261214-02/campaign/final-review/reconstructed-verification.json`、SHA-256 `0e21293ebeb3893f3eb20e967bd499b3d2dcab3da98bf7e490828ba1924481e2`。集計JSON SHA-256 `1f9a39825bb1100cb265a6492e1b7814c93b832c87aba3688a4dc8f7600f318f`。

## 固定した構成

`manual_mt_v1`：高速化済みBitboard、Manual固定係数 W0=(100,32,5,-6,25,-35,-12,0)、Alpha-Beta、時間優先型反復深化、Static Move Ordering、TT無効。時間管理は内部6.5秒、目標7秒、外部genmove期限10秒、通常応答1秒、起動5秒。Candidate-Bと同一構成で、探索・評価仕様を提出用に変更していない。比較は同一外部時間制限での実用棋力比較であり、同一ノード数・同一CPU時間の比較ではない。

mainの研究既定構成はCandidate-Bの採用MTに更新され、コミット `655adc5572a8de8733c557e1be2ab4a1bb534a6a` としてpush済み。提出ブランチはmain成果を統合し、Python互換性修正を保持する。提出用設定をmainへ逆マージしていない。

## 提出ZIP

- ZIP: `submissions/candidate-b/ranger-candidate-b-manual-mt-20261215-655adc5.zip`
- manifest: `submissions/candidate-b/ranger-candidate-b-manual-mt-20261215-655adc5.manifest.json`
- ZIP SHA-256: `9053fb214b79a64bb7ccfee23d146b6d2023c97e05dc0950d39904f6a8db9a26`
- ZIPサイズ: 31563 bytes
- main採用commit: `655adc5572a8de8733c557e1be2ab4a1bb534a6a`
- 提出ブランチ統合commit: `665c2834fb805c372ca1022b14b87c971a359e47`
- ZIP直下は7ファイルのみ。各memberのSHA-256とCRCをmanifest作成時に照合した。旧Phase 10-B ZIPは変更していない。

ZIPを `evaluation_results/toolchains/candidate-b-unpacked-20261215/` へ別展開し、開発リポジトリのimport pathや評価selector環境変数なしで実行した。CPython 3.13.5で起動/name 0.381秒、3.7.9で0.297秒。両方でask/play/showboard/result/quitが成功し、B(3,2)とW(2,4)を独立refereeで合法と確認。genmoveはそれぞれ6.177秒、6.177秒で、7秒目標・10秒外部期限内。通常応答は1秒以内、stderrなし。これはコマンド互換性・期限・合法性の確認であり、追加の対局や棋力評価ではない。

## 提出ブランチ・Git

`fix/server-python-compatibility` 上でmainを統合済み。mainのCandidate-B採用成果はこの提出ブランチへ反映し、互換性修正の既存履歴を維持した。Candidate-B提出物と本報告のcommit・push後、作業用main worktree（`evaluation_results/worktrees/main-integration`）がmainのままcleanであることを確認する。提出ブランチの既存未追跡 `candidate-b-preflight/` と `candidate-b-runs/` は未変更・未追加で保全する。

実際の提出サーバへのアップロードは行っていない。CPython 3.7.9は公式embeddable配布物を隔離して検証に使用した。提出環境実機の起動確認は未実施。
