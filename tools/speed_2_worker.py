"""Speed-1の計測入口で、登録済みの単独候補を1件だけ測る。"""

from __future__ import annotations

import cProfile
import json
import os
import sys
from functools import partial
from pathlib import Path
from unittest.mock import patch

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if __package__ or __name__ == '__main__':
    from reversi_player import timed_search
    from tools import speed_1_worker


def main() -> None:
    """既存のプロトコル・探索・メモリ計測を使い、候補を明示指定する。"""
    path = Path(os.environ['RANGER_SPEED_REQUEST'])
    request = json.loads(path.read_text(encoding='utf-8'))
    option = str(request['tt']['speed_option'])
    selected = partial(timed_search.search_iterative, speed_option=option)
    with patch.object(timed_search, 'search_iterative', selected):
        if request['mode'] == 'tt_profile':
            profile = cProfile.Profile()
            profile.runcall(speed_1_worker.main)
            profile.dump_stats(str(path.with_suffix('.pstats')))
        else:
            speed_1_worker.main()


if __name__ == '__main__':
    main()
