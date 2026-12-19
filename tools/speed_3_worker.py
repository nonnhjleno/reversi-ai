"""Speed-3の計測入口で、登録済みの候補を0個以上同時に指定して測る。"""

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
    """既存のプロトコル・探索・メモリ計測へ、候補の組を明示して渡す。"""
    path = Path(os.environ['RANGER_SPEED_REQUEST'])
    request = json.loads(path.read_text(encoding='utf-8'))
    tt = request['tt']
    if 'speed_options' in tt:
        options = tuple(str(item) for item in tt['speed_options'])
        selected = partial(timed_search.search_iterative, speed_options=options)
    else:
        option = str(tt.get('speed_option', 'baseline'))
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
