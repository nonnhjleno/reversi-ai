# Candidate-E 最終採用レビュー

2026年12月30日。正式独立評価 20261229-01 のCandidate-Eを正式採用し、6.5秒版と9秒版の提出候補を凍結する。両ZIPのmanifestは submissions/candidate-e/manifest.json に置く。

## 正式独立評価

凍結Candidate-Cとの6.5秒条件で50ペア100局、69勝30敗1分。勝点率69.5%（ペア単位95%区間62.0〜77.0%）、平均石差+9.43石（95%区間+5.32〜+13.67）。事前登録の勝点率55%以上、区間下限50%超、平均石差正、石差区間下限0超、全報告の検証、プロトコル・予算、全試合、環境の8基準を満たした。集計の元の状態は qualified_for_review、decision=undetermined であり、本記録で採用を決定した。独立監査のissuesは0件、全50ペアはeligible_final。Candidate-Dは同じ比較相手との別の100局で53.5%、平均+2.98石、採用基準未達。異なる実験のため差を評価器単独の効果とは扱わない。

有効50ペア中21ペアに cpu_unstable 診断が付いた。正式判定は登録した環境契約を変更せず実施した。42番ペアの初回試行はスタンバイ検出で除外され、再試行が採用された。正式評価の50ペアすべてでAI子プロセスのピークRSSは未取得で、補完していない。

## 凍結ZIP

6.5秒版は内部上限6.5秒、応答目標7秒。9秒版は内部上限なし、応答目標9.5秒、停止余裕0.5秒、新深度余裕1.0秒。9秒版は6.5秒版と時間設定以外のZIPメンバーが同一。いずれもL4重みのSHA-256は 584b82be00d83353ec1bf049f7e68bc79f436dee07ac8d78c32bf7c0b3d78dff。形式上の互換対応で正式評価済み入口・importを変更している。9秒版の100局正式独立評価は実施していない。

| ZIP | サイズ | SHA-256 |
|---|---:|---|
| ranger-candidate-e-65s.zip | 103013 bytes | 34dc718efdff590022c0ee23aef3e6120fde28ae5fc9253189c8aea472b0bac7 |
| ranger-candidate-e-90s.zip | 103007 bytes | ab6e4d53fab468b2db896d01446b0907a03d1026ef9a66fa568c4823a4825424 |

各11ファイルで展開サイズは約547KB。実通信はPython 3.13.5と3.14.11、各時間条件で1コア固定、7コマンド・合法手を確認した。6.5秒は3.14で6.175400秒・29,212,672 bytes、3.13で6.175346秒・30,240,768 bytes。9秒は3.14で9.000212秒・29,376,512 bytes、3.13で9.000173秒・30,232,576 bytes。メモリはZIP検証時のピークWorking Setであり、100局時のRSSではない。

Python 3.14は既存のWindows埋め込み版を使用した。初回の直接起動は埋め込み版の._pth設定がスクリプト所在ディレクトリを追加しないためimport失敗した。再検証では展開先を作業ディレクトリとし、配置先をsys.pathへ明示追加してrunpyで起動した。通常のPython 3.14やLinux提出サーバーでの直接起動は未確認。原記録は evaluation_results/submission-e/final-package-validation-2/protocol.json。大学サーバーへのアップロードは行っていない。

## 品質と引き継ぎ

CPython 3.13.5によるQuality Full quality-ed2c3d78986d40c4a6e3d8c73c104a83 は全工程PASS、pytest 2932件成功。Research Full quality-b735ae87f8ca4890abb90d12cc469278 は全工程PASS、pytest 2932件とresearch pytest 2件成功。ZIP互換変更の関連テスト31件とlintも成功した。

正式評価アーカイブは evaluation_results/submission-e/20261229-01-evidence.tar.gz、SHA-256 02f505fb486b67bdca93cd199f2bc9e6267efdc728dfd6c4750a2f4be0894047。独立監査はルート側 evaluation_results/submission-e/20261229-01-final-review/independent_audit.json。Book-1以降は別途事前登録し、凍結済み候補と独立評価条件を維持する。
