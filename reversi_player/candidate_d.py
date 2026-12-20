"""Speed-3 s5を適用したCandidate-Dの対戦プロトコル入口。

通常の通信・探索制御は ``reversi.main`` に委ね、探索呼び出しだけに
Speed-3 s5のオプションを渡す。TTは環境変数で指定せず、既定の無効を使う。
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING
from unittest.mock import patch

if TYPE_CHECKING:
    from . import reversi, timed_search
elif __package__:
    from . import reversi, timed_search
else:
    import reversi
    import timed_search

SPEED_OPTIONS = (
    'share_leaf_mask',
    'skip_leaf_coordinates',
    'known_coordinate',
    'unroll_w0_sum',
)


def main() -> None:
    """通常の探索制御と通信を使い、探索呼び出しにs5を適用する。

    評価設定を使う場合も検索設定は評価config側で与えられ、TT容量は
    既定の0のまま解決される。終了時には元の探索関数へ戻る。
    """
    search = partial(timed_search.search_iterative, speed_options=SPEED_OPTIONS)
    with patch.object(timed_search, 'search_iterative', search):
        reversi.main()


if __name__ == '__main__':
    main()
