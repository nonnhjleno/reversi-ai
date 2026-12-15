# Candidate-B 9秒版の提出パッケージ

## 変更範囲

提出済みCandidate-B ZIP（SHA-256 `9053fb214b79a64bb7ccfee23d146b6d2023c97e05dc0950d39904f6a8db9a26`）を基準とする。ZIP内7ファイルのうち変更は `response_config.json` と `timed_search.py` の時間上限定数だけで、残り5ファイルはバイト単位で同一。Manual W0、Bitboard、Alpha-Beta、時間優先型反復深化、Static Ordering、TT無効を維持し、Ordering研究の変更を含めない。

応答目標を7.0秒から9.5秒に変更した。従来どおり停止余裕は0.5秒、新反復開始余裕は1.0秒で、コマンド受付からの停止期限は9.0秒。既存の明示予算上限6.5秒では設定だけを変更しても早く停止するため、上限を9,473,684,210 nsに変更した。既存の予算処理は上限から5%の473,684,210 nsを予約するので、明示予算による停止期限は探索開始から9.0秒となり、受付から9.0秒の停止期限との早い方が使われる。新反復開始は同じ既存規則により探索開始から約7.579秒までに制限される。既存の停止処理と予約計算は変更していない。

## 検証

元のZIPと新ZIPの全メンバーを照合し、上記2ファイル以外が同一であること、時間上限定数以外の探索コードと他の時間設定が同一であることを回帰テストで確認した。元ZIPは上書きしていない。

新ZIPを空の別ディレクトリに展開し、CPython 3.13.5と3.7.9で各4局面（開始局面、9・18・27着手後、黒白各2）を外部プロセスから測った。独立refereeで着手の合法性と盤面を確認し、name、ask、play、showboard、result、genmove、quitを検証した。通常8試行のgenmove応答時間は平均9.000471秒、最大9.000821秒、9.5秒超・10秒超はともに0。起動最大0.231530秒、通常応答最大0.000407秒。stderrは空だった。

両Pythonについて各1試行で内部結果を別途記録した。受付からの停止期限は正確に9.0秒、停止検出は3.13.5で9.0000056秒、3.7.9で9.0000007秒。どちらも未完了反復を破棄し、最後の完了済み反復の値・着手を返した。

初回の3.7.9検証では既存埋込み環境の `python37._pth` が旧Candidate-B展開先を参照していたため、約6.18秒という無効な測定となった。元環境を変更せずに複製し、新ZIPの展開先だけを参照する隔離環境で再測定した。無効な測定も区別して原証拠に残している。8試行は限定的なローカル確認であり、提出サーバーでの期限遵守を保証するものではない。

## 成果物

- ZIP: `submissions/candidate-b/ranger-candidate-b-manual-mt-9s-20261216.zip`
- ZIP SHA-256: `52f882c48e0a299a3cf3be532be22da9b3d42a9dab5643af092940f0c834d1b2`
- manifest: `submissions/candidate-b/ranger-candidate-b-manual-mt-9s-20261216.manifest.json`
- 原証拠: `submissions/candidate-b/ranger-candidate-b-manual-mt-9s-20261216.evidence.tar.gz`
- 提出用ブランチの基準commit: `411c157abf3fd9458d02178a7f0543849d5c83d0`
- 回帰テスト: `tests/test_candidate_b_9s_package.py` と `tests/test_ai_phase5.py` の219件PASS

ZIPは提出サーバーへアップロードしていない。mainの研究用6.5秒設定は変更していない。

品質Fullは分離worktreeで全工程PASS、pytest 2,268件成功、独立Smoke PASS。提出用ブランチと追跡ファイル374件・今回の成果物7件の実bytesが一致した。初回の提出用worktreeでのFullは、既存の未追跡検証コード、旧テスト、過去ZIPのリンク欠損、および今回の複製Pythonの配置により18件失敗した。既存未追跡データは移動せず、複製Pythonを差分に置き換え、旧テストを現行Candidate-Bの仕様に合わせた。検証用worktreeにはmain保管済みの旧Phase 5資産6件を依存資産としてコピーし、失敗項目20件の再検証後にFullを通した。両Fullの品質証拠は `submissions/candidate-b/ranger-candidate-b-manual-mt-9s-20261216.quality-evidence.tar.gz` に保存した。
