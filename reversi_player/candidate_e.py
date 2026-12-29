"""Eval-1B L4評価器とSpeed-3 s5を適用したCandidate-Eの対戦プロトコル入口。

通常の通信・探索制御は ``reversi.main`` に委ね、探索呼び出しだけに固定L4
評価器、時間policy、TT無効、移動順序、Speed-3 s5の3オプションを渡す。
L4重みはリポジトリの ``research_data/eval-1b/fit-100000.json`` を読み、
固定SHA-256を起動時に照合する。
"""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import sys
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import patch

_FILE_PATH = Path(__file__).resolve()
_REPO_ROOT = _FILE_PATH.parents[1] if len(_FILE_PATH.parents) > 1 else _FILE_PATH.parent
_REPO_LAYOUT = (_REPO_ROOT / 'reversi_player' / 'candidate_e.py').is_file() and (
    _REPO_ROOT / 'pyproject.toml'
).is_file()
if TYPE_CHECKING:
    from reversi_player import ai_engine, eval_1b_sparse, reversi, timed_search
elif _REPO_LAYOUT:
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))
    from reversi_player import (  # noqa: E402 - runpy起動時にリポジトリルートを追加するため
        ai_engine,
        eval_1b_sparse,
        reversi,
        timed_search,
    )
else:
    # 提出ZIPの平坦展開では同梱moduleを同じディレクトリから読み込む。
    import ai_engine
    import eval_1b_sparse
    import reversi
    import timed_search

L4_RELATIVE_PATH = 'research_data/eval-1b/fit-100000.json'
L4_PATH = _REPO_ROOT / L4_RELATIVE_PATH if _REPO_LAYOUT else _FILE_PATH.with_name('fit-100000.json')
L4_SHA256 = '584b82be00d83353ec1bf049f7e68bc79f436dee07ac8d78c32bf7c0b3d78dff'
SPEED_OPTIONS = ('share_leaf_mask', 'skip_leaf_coordinates', 'known_coordinate')
INTERNAL_LIMIT_NS = 6_500_000_000
RESPONSE_POLICY = timed_search.ResponsePolicy(
    target_ns=7_000_000_000,
    new_depth_margin_ns=1_000_000_000,
    stop_margin_ns=500_000_000,
    max_depth=6,
    research_depth='time',
)


def _load_l4_model(path: Path | None = None) -> eval_1b_sparse.SparseModel:
    """固定L4重みを読み、実bytesのSHA-256と形状を確認して評価器を返す。"""
    target = L4_PATH if path is None else path
    data = target.read_bytes()
    if sha256(data).hexdigest() != L4_SHA256:
        raise ValueError('candidate_e_l4_hash_mismatch')
    raw: object = json.loads(data.decode('utf-8'))
    if not isinstance(raw, dict):
        raise ValueError('candidate_e_l4_invalid_json')
    models = raw.get('models')
    if not isinstance(models, dict):
        raise ValueError('candidate_e_l4_models_missing')
    rows = models.get('l4')
    if not isinstance(rows, list):
        raise ValueError('candidate_e_l4_weights_missing')
    weights: list[tuple[int, ...]] = []
    for row in rows:
        if not isinstance(row, list) or any(type(value) is not int for value in row):
            raise ValueError('candidate_e_l4_weights_invalid')
        weights.append(tuple(cast(list[int], row)))
    if len(weights) != 65 or any(len(row) != 12 for row in weights):
        raise ValueError('candidate_e_l4_weights_shape_invalid')
    return eval_1b_sparse.SparseModel(tuple(weights))


def main() -> None:
    """通常の探索制御と通信を使い、L4評価器とs5を探索呼び出しへ適用する。"""
    model = _load_l4_model()
    original = timed_search.search_iterative

    def wrapped_search(
        rows: ai_engine.BoardRows,
        color: str,
        moves: ai_engine.LegalMoves,
        legal_moves_for: ai_engine.LegalMovesFor,
        apply_move: ai_engine.ApplyMove,
        **kwargs: Any,
    ) -> timed_search.TimedResult:
        kwargs['policy'] = RESPONSE_POLICY
        kwargs['limit_ns'] = INTERNAL_LIMIT_NS
        kwargs['tt_capacity'] = 0
        kwargs['move_ordering'] = 'adap-d3-ekh-m1'
        kwargs['board_backend'] = 'bitboard'
        kwargs['bitboard_evaluator'] = model
        kwargs['speed_options'] = SPEED_OPTIONS
        kwargs['masked_bitboard_evaluator'] = model.unrolled
        return original(
            rows,
            color,
            moves,
            legal_moves_for,
            apply_move,
            **kwargs,
        )

    with patch.object(timed_search, 'search_iterative', wrapped_search):
        reversi.main()


if __name__ == '__main__':
    main()
