"""Speed-3 s5を適用したCandidate-D準備用の対戦プロトコル入口。"""

from __future__ import annotations

import sys
from functools import partial
from pathlib import Path
from unittest.mock import patch

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reversi_player import reversi, timed_search

SPEED_OPTIONS = (
    'share_leaf_mask',
    'skip_leaf_coordinates',
    'known_coordinate',
    'unroll_w0_sum',
)


def main() -> None:
    """通常の探索制御と通信を使い、探索呼び出しにs5を適用する。

    無指定起動時の探索時間・評価器・着手順は通常起動と同じ。
    評価環境変数を使う場合はBitboardとmanual-mobilityが必要である。
    """
    search = partial(timed_search.search_iterative, speed_options=SPEED_OPTIONS)
    with patch.object(timed_search, 'search_iterative', search):
        reversi.main()


if __name__ == '__main__':
    main()
