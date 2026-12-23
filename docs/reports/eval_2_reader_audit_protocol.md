# 開発台帳読取の少数実データ監査

ID `eval-2-development-reader-audit-01`。新読取器の入力境界と実台帳の互換性を検査するだけで、モデルの学習・選定、test、教師生成、対局、性能評価は行わない。旧Eval-1B台帳は読み取り専用。train先頭128・validation先頭32の教師付き局面を、Game Analysis保護対局1局を除いた既存cohort順で取得する。seedは使わない。各splitの件数・対局数・除外行数・選択されたID／対局／seq／教師値のSHA-256のみ保存し、読み取った値で選定しない。

台帳SHA-256 `1d56ea5a8641318962d91e5a281abc834a55a8ed1fac12926c43fa7b3b57fb6a`、保護対局を含む旧population SHA-256 `eab0cfe524d5fd65997680ed9ee53ff5b18ca17cf8b73ba8bb61db7229950374`。監査スクリプト `evaluation_results/eval-2-initial/development-reader-audit.py.txt` のSHA-256は `cbe159c22dd00d3e4aff8a0dbcf89a6f43cefac6634949b2856b71ce4fc1f648`。依存sourceの実bytes SHA-256は次のとおり。

- `tools/eval_2_data.py`: `8500a3d7ed6856fad08d0b1730b26cd675731c2a56b672c869175c716e215cf7`
- `tools/eval_1b_data.py`: `df001259863afc058cb9a41039e3c9a5bc8daabf90d37208583365a3f7afaa04`
- `tools/phase11_data.py`: `131807107ac259d23299b20c5a4f54be711cf0a89ee0d9cc65da13692b55da4a`
- `reversi_player/bitboard.py`: `825398d6c195e12a250893e6048d69fb431d75614261ab1dd29fdd8a774035c9`

直接CPython 3.13.5・1プロセス、既存 `tools.quality.run_step`、外部上限120秒。実行前に上記sourceとスクリプトのhashを照合する。台帳hashは読取器が前後照合する。出力JSON・ログ・実argv・終了値は `evaluation_results/eval-2-initial/development-reader-audit*` に新規保存。欠落、hash不一致、ラベル不足、分割またぎ、位置ID不一致、非zero、timeoutは停止し原証拠を保持する。失敗後に条件を変えて同じ出力へ上書きしない。

この監査は選択前後の全棋譜や正式独立評価資産との重複排除、保護対局一覧の完全性、モデル性能を検証しない。学習の開始条件は別途登録する。

## WAL・journal検出追加後の別監査

ID `eval-2-development-reader-audit-02`。上記01の結果を保持し、読取器がWAL・journalの存在を拒否するよう変更した後、同じ128/32件の条件で別出力に検証する。入力と残りの依存hash・予算・失敗条件は01と同じ。新 `tools/eval_2_data.py` のSHA-256は `cfaa953f9d9e2b77041dded34c4c3af4250745b2de96662ee40bc16866020d68`、監査スクリプト `development-reader-audit-v2.py.txt` は `6c8576d9a639da25f7b48bf4b722679d3a54da7d6c3d082c2d32565d18339f73`。結果・ログ・実終了値はすべて `development-reader-audit-v2*` として新規に保存し、先行結果を上書きしない。両監査の選択hashも照合する。WALまたはjournalが存在する場合は読み進めず停止する。
