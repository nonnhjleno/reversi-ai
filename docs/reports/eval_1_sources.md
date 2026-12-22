# Eval-1のデータと教師

| 配布物・資料 | 採取条件・用途 | 利用条件・品質 |
|---|---|---|
| WTHOR 2024 | FFO公式の `WTH_2024.wtb`、196,604 bytes、2,891局。挿入されていないパスを合法手の有無から復元し、実際の盤上石差とWTHOR結果欄を別々に保存した | FFOが公開配布。明示的な再配布許諾は確認できなかったため原棋譜はGit管理外に保存した。対局者の腕・進行に依存する結果値であり、意思決定の正解値としては使わない |
| Egaroucid Console 7.8.2 Windows SIMD | GPL-3.0の公式バイナリを1スレッド・定石帳なし・hash 25で実行。level 5と9の全合法手別の探索値・着手・深度表記・探索ノードを保存 | 中盤スコアは手番基準の終局石差の推定。着手値には探索深度と選択探索の影響がある。終盤の正着は独立oracleで照合する |
| Edax 4.6 | 公式Windows版を取得し、`data/eval.dat` と1タスク・level 9・定石帳なしで12局面を照合した | GPL-3.0。深度と手番側スコアを原出力に保存した |
| Egaroucid 公開学習データ | v0002はlevel 11のEgaroucid 7.8.0とEdax 4.5.5による5,200万局。v0001の25,514,097局面には序盤のlevel 17探索値と以後の自己対戦終局石差が入る | 評価関数学習に利用可能。棋譜の再配布は禁止。v0001の2種類の目的値は来歴を区別する。公開アーカイブの全取得は今回の4,096局面スクリーニングには不要と判断した |
| Logistello | Buroの一次資料を参照。パターンと特徴の学習、自己対戦に基づく更新を後続研究の資料とする | 本研究の教師値には使わない |
| Ranger Phase 11・Phase 6.5 | 既存D4正規化、Bitboard変換、特徴と評価実装を再利用。過去の凍結分割は保全する | 新規の検証と過去の独立評価が混ざらないよう、棋譜と教師値は追加投入しない |
| Game Analysis | version-6由来の56局面を開発回帰に用いる | 私的資産をGit管理外に保持する。過去の参照探索値はW0系の相対尺度であり、Egaroucidの石差評価と合算しない |

## 取得と照合

- WTHOR 2024のSHA-256は `cfb0a86eac305d3de8399a600de99241bd0f0ddceb9431381c70a471281494fb`。[公式配布](https://www.ffothello.org/informatique/la-base-wthor/)・[棋譜ファイル](https://www.ffothello.org/wthor/base/WTH_2024.wtb)・[形式](https://www.ffothello.org/wthor/Format_WThor.pdf)
- Egaroucid ZIPのSHA-256は `812007d484047ed3a84e991bf5f3ed322bf10b3beb9a40670336580ba1bb4630`。実行ファイルと2つの評価ファイルはコードでSHA-256を照合する。[公式コンソール版と引数](https://www.egaroucid.nyanyan.dev/en/console/)・[固定版ZIP](https://github.com/Nyanyan/Egaroucid/releases/download/console_v7.8.2/Egaroucid_for_Console_7_8_2_Windows_SIMD.zip)
- Edax 4.6 Windows ZIPのSHA-256は `400e4a4912b991eb9d23a2405f4c33e151fd8fc61e1568f280471a17e368fcb1`。Windows x86-64-v2実行ファイルは `a0c502713d1ab9c67f70a94e1929d63fde99f00061e0a631e4ef858e2928191c`。評価資産は `f8b2299612d9fa4414157e70e932636e33111c2602d0c2fc382a7d90ef21b792`。 [Edax 4.6リリース](https://github.com/abulmo/edax-reversi/releases/tag/v4.6)・[Edaxのソースとライセンス](https://github.com/abulmo/edax-reversi)
- [Egaroucid学習データの来歴と利用規約](https://www.egaroucid.nyanyan.dev/ja/technology/train-data/)
- [Logistelloの評価関数と学習](https://skatgame.net/mburo/ps/log-overview.pdf)

[再実行手順](eval_1_guide.md)と、各実行のGit管理外の証拠一覧を参照する。
