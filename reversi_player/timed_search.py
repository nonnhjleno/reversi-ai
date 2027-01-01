"""実経過時間で反復深化を協調的に中断する。固定深度の参照探索は変更しない。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import time
from typing import TYPE_CHECKING, Callable, cast

if TYPE_CHECKING:
    from typing import TypeAlias

    from reversi_player import ai_engine
    from reversi_player.bitboard import BitPosition

    BitboardEvaluator: TypeAlias = Callable[[BitPosition, str], float]
    MaskedBitboardEvaluator: TypeAlias = Callable[[BitPosition, str, int], float]
    _Snapshot: TypeAlias = ai_engine.BoardRows | BitPosition
    _PrincipalLine: TypeAlias = tuple[ai_engine.Move | None, ...]
    _BoardMetricKey: TypeAlias = float | tuple[int, int]
elif __package__:
    from . import ai_engine
else:
    import ai_engine

Clock: TypeAlias = Callable[[], int]
_CORNERS = ((0, 0), (7, 0), (0, 7), (7, 7))
DEFAULT_TIMED_DEPTH = 4
MAX_TIMED_DEPTH = 6
SEARCH_DEPTH_ENV = 'REVERSI_MAX_DEPTH'
RESEARCH_DEPTH_ENV = 'REVERSI_RESEARCH_DEPTH'
_RESEARCH_DEPTHS = (6, 7, 8)
MOVE_ORDERING_ENV = 'REVERSI_MOVE_ORDERING'
BOARD_BACKEND_ENV = 'REVERSI_BOARD_BACKEND'
MIN_TIME_BUDGET_NS = 1_000_000
MAX_TIME_BUDGET_NS = 6_500_000_000


@dataclass(frozen=True)
class ResponsePolicy:
    """受付からの単一期限と予約分。実測前の値は安全保証ではない。"""

    target_ns: int = 7_000_000_000
    new_depth_margin_ns: int = 1_000_000_000
    stop_margin_ns: int = 500_000_000
    max_depth: int = DEFAULT_TIMED_DEPTH
    research_depth: int | str | None = None

    def __post_init__(self) -> None:
        """通常intだけを許し、開始限界・途中停止・外部期限の順序を検査する。"""
        if any(
            type(v) is not int
            for v in (self.target_ns, self.new_depth_margin_ns, self.stop_margin_ns, self.max_depth)
        ) or not (
            0 < self.stop_margin_ns < self.new_depth_margin_ns < self.target_ns < 10_000_000_000
            and 1 <= self.max_depth <= MAX_TIMED_DEPTH
        ):
            raise ValueError('invalid_response_policy')
        depth = self.research_depth
        if (
            depth is not None
            and depth != 'time'
            and (type(depth) is not int or depth not in _RESEARCH_DEPTHS)
        ):
            raise ValueError('invalid_research_depth')


def load_policy(
    *,
    max_depth: int | None = None,
    research_depth: int | str | None = None,
) -> ResponsePolicy:
    """scriptと同じディレクトリの提出設定を読む。欠損や未知項目は伝播・拒否する。"""
    raw: object = json.loads(
        Path(__file__).with_name('response_config.json').read_text(encoding='utf-8')
    )
    keys = {'target_ns', 'new_depth_margin_ns', 'stop_margin_ns', 'max_depth'}
    if not isinstance(raw, dict) or set(raw) != keys:
        raise ValueError('invalid_response_config')
    values = cast('dict[str, object]', raw)
    if any(type(v) is not int for v in values.values()):
        raise ValueError('invalid_response_config')
    policy = ResponsePolicy(**cast('dict[str, int]', values))
    if max_depth is None and research_depth is None:
        return policy
    return ResponsePolicy(
        policy.target_ns,
        policy.new_depth_margin_ns,
        policy.stop_margin_ns,
        policy.max_depth if max_depth is None else max_depth,
        research_depth,
    )


@dataclass(frozen=True)
class TimedResult:
    """完了反復だけの値と着手、途中中断分も含む実作業量を保持する。"""

    move: ai_engine.Move | None
    value: float | None
    completed_depth: int
    max_depth_started: int
    nodes: int
    leaves: int
    passes: int
    cutoffs: int
    stop_reason: str
    stop_deadline_ns: int
    stop_requested_ns: int | None


@dataclass(frozen=True)
class Iteration:
    """実際に開始した反復の経過時間と追加作業量。"""

    depth: int
    completed: bool
    elapsed_ns: int
    nodes: int
    leaves: int
    value: float | None
    move: ai_engine.Move | None


@dataclass(frozen=True)
class RootActionIteration:
    """1反復内のroot着手別検索結果。値のbound種別と経過時刻を保持する。"""

    depth: int
    move: ai_engine.Move
    completed: bool
    elapsed_ns: int
    action_elapsed_ns: int
    nodes: int
    leaves: int
    value: float | None
    bound: str | None


@dataclass
class OrderingDiagnostics:
    """最大深度の診断で、着手順の費用と主変化の利用を実測する。"""

    ordering_ns: int = 0
    first_cutoffs: int = 0
    pv_candidates: int = 0
    pv_legal: int = 0
    pv_promoted: int = 0
    pv_exact_nodes: int = 0
    pv_exact_best: int = 0
    completed_lines: list[_PrincipalLine] = field(default_factory=list)
    ordering_nodes: int = 0
    root_ordering_ns: int = 0
    internal_ordering_ns: int = 0
    eager_attempts: int = 0
    eager_cutoffs: int = 0
    children_reused: int = 0
    legal_masks_reused: int = 0
    board_evals: int = 0


@dataclass
class HashMoveDiagnostics:
    """TT最善手を着手順に使った回数と合法性・初手探索・反復間再利用を記録する。"""

    lookups: int = 0
    hits: int = 0
    legal: int = 0
    illegal: int = 0
    first_explored: int = 0
    first_cutoffs: int = 0
    same_iteration_hits: int = 0
    cross_iteration_hits: int = 0
    duplicate_moves_avoided: int = 0
    lookup_ns: int = 0


@dataclass(frozen=True)
class _OrderingSpec:
    """着手順方式ごとの盤面評価・履歴・先行探索・適応条件を保持する。"""

    board_metric: str | None = None
    use_killer: bool = False
    use_history: bool = False
    history_before_board: bool = False
    eager_killer: bool = False
    min_remaining: int = 1
    apply_root: bool = True
    apply_internal: bool = True
    endgame_static_empties: int = 0
    reorders_root: bool = False
    root_hint_first: bool = False


_ORDERING_SPECS: dict[str, _OrderingSpec] = {
    'static': _OrderingSpec(),
    'pv': _OrderingSpec(),
    'root-pv': _OrderingSpec(reorders_root=True),
    'root-pv-line': _OrderingSpec(reorders_root=True),
    'root-rank': _OrderingSpec(reorders_root=True),
    'killer': _OrderingSpec(use_killer=True),
    'history': _OrderingSpec(use_history=True),
    'killer-history': _OrderingSpec(use_killer=True, use_history=True),
    'm1-mobility': _OrderingSpec(board_metric='m1', reorders_root=True),
    'm2-potential': _OrderingSpec(board_metric='m2', reorders_root=True),
    'm3-mob-pot': _OrderingSpec(board_metric='m3', reorders_root=True),
    'm4-light-eval': _OrderingSpec(board_metric='m4', reorders_root=True),
    'm5-w0-eval': _OrderingSpec(board_metric='m5', reorders_root=True),
    'm6-shallow-search': _OrderingSpec(
        board_metric='m6', min_remaining=3, apply_internal=False, reorders_root=True
    ),
    'killer-m1': _OrderingSpec(board_metric='m1', use_killer=True, reorders_root=True),
    'killer-history-m1': _OrderingSpec(
        board_metric='m1', use_killer=True, use_history=True, reorders_root=True
    ),
    'killer-m3': _OrderingSpec(board_metric='m3', use_killer=True, reorders_root=True),
    'killer-history-m3': _OrderingSpec(
        board_metric='m3', use_killer=True, use_history=True, reorders_root=True
    ),
    'eager-killer-m1': _OrderingSpec(
        board_metric='m1', use_killer=True, eager_killer=True, reorders_root=True
    ),
    'eager-killer-history-m1': _OrderingSpec(
        board_metric='m1', use_killer=True, use_history=True, eager_killer=True, reorders_root=True
    ),
    'eager-killer-m3': _OrderingSpec(
        board_metric='m3', use_killer=True, eager_killer=True, reorders_root=True
    ),
    'eager-killer-history-m3': _OrderingSpec(
        board_metric='m3', use_killer=True, use_history=True, eager_killer=True, reorders_root=True
    ),
    'adap-d2-ekh-m1': _OrderingSpec(
        board_metric='m1',
        use_killer=True,
        use_history=True,
        eager_killer=True,
        min_remaining=2,
        reorders_root=True,
    ),
    'adap-d3-ekh-m1': _OrderingSpec(
        board_metric='m1',
        use_killer=True,
        use_history=True,
        eager_killer=True,
        min_remaining=3,
        reorders_root=True,
    ),
    'adap-d4-ekh-m1': _OrderingSpec(
        board_metric='m1',
        use_killer=True,
        use_history=True,
        eager_killer=True,
        min_remaining=4,
        reorders_root=True,
    ),
    'adap-d5-ekh-m1': _OrderingSpec(
        board_metric='m1',
        use_killer=True,
        use_history=True,
        eager_killer=True,
        min_remaining=5,
        reorders_root=True,
    ),
    'adap-int-ekh-m1': _OrderingSpec(
        board_metric='m1',
        use_killer=True,
        use_history=True,
        eager_killer=True,
        apply_root=False,
        reorders_root=False,
    ),
    # TTと併用する統合実験用の別名。既存のTT非対応名の拒否契約は維持する。
    'adap-tt-d2-ekh-m1': _OrderingSpec(
        board_metric='m1',
        use_killer=True,
        use_history=True,
        eager_killer=True,
        min_remaining=2,
        reorders_root=True,
    ),
    'adap-tt-d4-ekh-m1': _OrderingSpec(
        board_metric='m1',
        use_killer=True,
        use_history=True,
        eager_killer=True,
        min_remaining=4,
        reorders_root=True,
    ),
    'adap-tt-d5-ekh-m1': _OrderingSpec(
        board_metric='m1',
        use_killer=True,
        use_history=True,
        eager_killer=True,
        min_remaining=5,
        reorders_root=True,
    ),
    'adap-tt-int-ekh-m1': _OrderingSpec(
        board_metric='m1',
        use_killer=True,
        use_history=True,
        eager_killer=True,
        apply_root=False,
        reorders_root=False,
    ),
    'adap-tt-rootpv-d3-ekh-m1': _OrderingSpec(
        board_metric='m1',
        use_killer=True,
        use_history=True,
        eager_killer=True,
        min_remaining=3,
        reorders_root=True,
        root_hint_first=True,
    ),
    'adap-histfirst-ekh-m1': _OrderingSpec(
        board_metric='m1',
        use_killer=True,
        use_history=True,
        history_before_board=True,
        eager_killer=True,
        reorders_root=True,
    ),
    'adap-end10-ekh-m1': _OrderingSpec(
        board_metric='m1',
        use_killer=True,
        use_history=True,
        eager_killer=True,
        endgame_static_empties=10,
        reorders_root=True,
    ),
    'adap-d3-ekh-m3': _OrderingSpec(
        board_metric='m3',
        use_killer=True,
        use_history=True,
        eager_killer=True,
        min_remaining=3,
        reorders_root=True,
    ),
    'adap-d5-ekh-m3': _OrderingSpec(
        board_metric='m3',
        use_killer=True,
        use_history=True,
        eager_killer=True,
        min_remaining=5,
        reorders_root=True,
    ),
    'adap-int-ekh-m3': _OrderingSpec(
        board_metric='m3',
        use_killer=True,
        use_history=True,
        eager_killer=True,
        apply_root=False,
        reorders_root=False,
    ),
    'adap-histfirst-ekh-m3': _OrderingSpec(
        board_metric='m3',
        use_killer=True,
        use_history=True,
        history_before_board=True,
        eager_killer=True,
        reorders_root=True,
    ),
    'adap-end10-ekh-m3': _OrderingSpec(
        board_metric='m3',
        use_killer=True,
        use_history=True,
        eager_killer=True,
        endgame_static_empties=10,
        reorders_root=True,
    ),
}


_TT_COMPATIBLE_ORDERINGS = frozenset(
    (
        'static',
        'adap-d3-ekh-m1',
        'adap-tt-d2-ekh-m1',
        'adap-tt-d4-ekh-m1',
        'adap-tt-d5-ekh-m1',
        'adap-tt-int-ekh-m1',
        'adap-tt-rootpv-d3-ekh-m1',
    )
)


def validate_move_ordering(value: object, ordered: bool, tt_capacity: int) -> str:
    """従来順と、実験用の着手順設定を受け付ける。

    TT-1の検証対象は固定したadap-d3-ekh-m1とstaticだけとし、
    それ以外のOrdering実験とTTの同時有効化は拒否する。
    """
    if not isinstance(value, str) or value not in _ORDERING_SPECS:
        raise ValueError('invalid_move_ordering')
    if value != 'static' and (
        not ordered or (tt_capacity and value not in _TT_COMPATIBLE_ORDERINGS)
    ):
        raise ValueError('pv_requires_static_order_and_disabled_tt')
    return value


def validate_board_backend(
    value: object, ordered: bool, move_ordering: str, tt_capacity: int
) -> str:
    """盤面方式を検証し、Bitboardに未対応の探索実験を混ぜる設定を拒否する。"""
    if not isinstance(value, str) or value not in ('array', 'bitboard'):
        raise ValueError('invalid_board_backend')
    if value == 'bitboard' and (
        not ordered
        or move_ordering == 'pv'
        or (tt_capacity and move_ordering not in _TT_COMPATIBLE_ORDERINGS)
    ):
        raise ValueError('bitboard_requires_static_order_and_disabled_tt')
    return value


class _SearchInterrupted(Exception):
    """時間確認だけが発生させる内部制御。通常例外の代用にしない。"""


def _moves(value: ai_engine.LegalMoves) -> ai_engine.LegalMoves:
    """callbackの候補形状を検査する。完全性はstatelessルールの契約である。"""
    if (
        type(value) is not tuple
        or any(
            type(m) is not tuple
            or len(m) != 2
            or any(type(n) is not int or not 0 <= n < 8 for n in m)
            for m in value
        )
        or len(set(value)) != len(value)
    ):
        raise ValueError('invalid_legal_moves')
    return value


_SPEED_OPTIONS = frozenset(
    (
        'baseline',
        'share_leaf_mask',
        'skip_leaf_coordinates',
        'reuse_pass_moves',
        'known_coordinate',
        'unroll_w0_sum',
    )
)
_SPEED_CANDIDATE_ORDER = (
    'share_leaf_mask',
    'skip_leaf_coordinates',
    'reuse_pass_moves',
    'known_coordinate',
    'unroll_w0_sum',
)


def _resolve_speed_options(speed_option: object, speed_options: object) -> tuple[str, ...]:
    """単独指定と複数指定を検証し、順序に依存しない候補名の組へ正規化する。"""
    if not isinstance(speed_option, str) or speed_option not in _SPEED_OPTIONS:
        raise ValueError('invalid_speed_option')
    legacy = () if speed_option == 'baseline' else (speed_option,)
    if speed_options is None:
        return legacy
    if not isinstance(speed_options, (list, tuple)) or any(
        not isinstance(item, str) for item in speed_options
    ):
        raise ValueError('invalid_speed_options')
    items = cast(tuple[str, ...], tuple(speed_options))
    if not items:
        if legacy:
            raise ValueError('conflicting_speed_option')
        return ()
    if 'baseline' in items:
        if items != ('baseline',) or legacy:
            raise ValueError('invalid_speed_option_combination')
        return ()
    if any(item not in _SPEED_OPTIONS - {'baseline'} for item in items):
        raise ValueError('invalid_speed_option')
    if len(set(items)) != len(items):
        raise ValueError('duplicate_speed_option')
    if 'reuse_pass_moves' in items and len(items) > 1:
        raise ValueError('unsupported_speed_option_combination')
    resolved = tuple(item for item in _SPEED_CANDIDATE_ORDER if item in items)
    if legacy and resolved != legacy:
        raise ValueError('conflicting_speed_option')
    return resolved


def search_iterative(
    rows: ai_engine.BoardRows,
    color: str,
    root_moves: ai_engine.LegalMoves,
    legal_moves_for: ai_engine.LegalMovesFor,
    apply_move: ai_engine.ApplyMove,
    *,
    command_received_ns: int,
    policy: ResponsePolicy,
    limit_ns: int | None = None,
    clock: Clock | None = None,
    ordered: bool = True,
    leaf_evaluator: ai_engine.LeafEvaluator | None = None,
    tt_capacity: int = 0,
    tt_stats: ai_engine.TTDiagnostics | None = None,
    iterations: list[Iteration] | None = None,
    root_action_trace: list[RootActionIteration] | None = None,
    move_ordering: str = 'static',
    ordering_stats: OrderingDiagnostics | None = None,
    board_backend: str = 'array',
    bitboard_evaluator: BitboardEvaluator | None = None,
    reuse_ordering_children: bool = True,
    tt_move_ordering: bool = False,
    tt_value_reuse: bool = True,
    tt_iteration_reuse: bool = True,
    hash_move_stats: HashMoveDiagnostics | None = None,
    tt_key_mode: str = 'object',
    tt_replacement: str = 'tt1',
    tt_ways: int = 1,
    tt_min_probe_depth: int = 0,
    tt_min_store_depth: int = 0,
    tt_profile: bool = False,
    speed_option: str = 'baseline',
    speed_options: tuple[str, ...] | list[str] | None = None,
    masked_bitboard_evaluator: MaskedBitboardEvaluator | None = None,
    predictive_factor: float | None = None,
    single_move_fast: bool = False,
    root_preferred_moves: Sequence[ai_engine.Move] = (),
) -> TimedResult:
    """全反復で期限を共有し、完全rootが戻った深度だけを採用する。

    root候補は本体の完全な列挙。rootパス・終局は探索なし。途中で止まった
    深度の値は公開せず、深度1未完了なら最初の(y,x)合法手とvalue=None。
    `predictive_factor` は直前反復の実測時間から次深度の費用を予測し、
    新深度の開始期限に収まらない見込みなら開始しない研究用条件。
    `single_move_fast` は合法手が1つだけのとき合法手をそのまま返す研究用条件。
    `root_preferred_moves` は根の合法手の探索順だけを優先するBook候補であり、
    選択基準・評価値・反復の完全性は変えない。
    callback/時計/入力の例外は伝播し、実盤面・乱数・入出力は変更しない。
    """
    ai_engine.validate_position(rows, color)
    _moves(root_moves)
    preferred_root = tuple(root_preferred_moves)
    if any(
        type(move) is not tuple
        or len(move) != 2
        or any(type(axis) is not int or not 0 <= axis < 8 for axis in move)
        for move in preferred_root
    ) or len(set(preferred_root)) != len(preferred_root):
        raise ValueError('invalid_root_preferred_moves')
    if (
        not isinstance(policy, ResponsePolicy)
        or not callable(legal_moves_for)
        or not callable(apply_move)
    ):
        raise ValueError('invalid_search_callback_or_policy')
    if type(command_received_ns) is not int or command_received_ns < 0:
        raise ValueError('invalid_command_clock')
    if limit_ns is not None and (
        type(limit_ns) is not int or not MIN_TIME_BUDGET_NS <= limit_ns <= MAX_TIME_BUDGET_NS
    ):
        raise ValueError('unsupported_time_budget')
    if (
        type(ordered) is not bool
        or type(reuse_ordering_children) is not bool
        or type(tt_move_ordering) is not bool
        or type(tt_value_reuse) is not bool
        or type(tt_iteration_reuse) is not bool
        or type(single_move_fast) is not bool
        or (
            predictive_factor is not None
            and (
                isinstance(predictive_factor, bool)
                or not isinstance(predictive_factor, (int, float))
                or not math.isfinite(predictive_factor)
                or predictive_factor <= 0
            )
        )
        or (hash_move_stats is not None and not isinstance(hash_move_stats, HashMoveDiagnostics))
        or (clock is not None and not callable(clock))
    ):
        raise ValueError('invalid_search_order_or_clock')
    now = clock if clock is not None else time.perf_counter_ns
    previous = now()
    if type(previous) is not int or previous < command_received_ns:
        raise ValueError('invalid_search_clock')
    stop_deadline = command_received_ns + policy.target_ns - policy.stop_margin_ns
    start_deadline = command_received_ns + policy.target_ns - policy.new_depth_margin_ns
    if limit_ns is not None:
        # 実測した停止遅れの余裕を確保する。要求上限自体は緩和しない。
        reserve = max(100_000, min(120_000_000, limit_ns * 4 // 5), limit_ns // 20)
        time_stop = previous + limit_ns - reserve
        stop_deadline = min(stop_deadline, time_stop)
        start_deadline = min(
            start_deadline,
            previous + limit_ns * 8 // 10,
            time_stop - min(1_000_000, limit_ns // 20),
        )
    nodes = leaves = passes = cutoffs = started = completed = 0
    profile_key_ns = 0
    stop_requested: int | None = None
    chosen = min(root_moves, key=lambda m: (m[1], m[0])) if root_moves else None
    exact_value: float | None = None
    reason = 'max_depth_completed' if root_moves else 'no_legal_move'
    capacity = ai_engine.validate_tt_capacity(tt_capacity)
    table: ai_engine._TranspositionTable | None = None
    key_mode, replacement, tt_ways_value, min_probe_depth, min_store_depth, profile = (
        ai_engine.validate_tt_options(
            tt_key_mode, tt_replacement, tt_ways, tt_min_probe_depth, tt_min_store_depth, tt_profile
        )
    )
    mode = validate_move_ordering(move_ordering, ordered, capacity)
    spec = _ORDERING_SPECS[mode]
    backend = validate_board_backend(board_backend, ordered, mode, capacity)
    if capacity and key_mode != 'object' and backend != 'bitboard':
        raise ValueError('packed_tt_key_requires_bitboard')
    if bitboard_evaluator is not None and (
        backend != 'bitboard' or not callable(bitboard_evaluator)
    ):
        raise ValueError('direct_evaluation_requires_bitboard')
    research_depth = policy.research_depth
    if research_depth is not None and (backend != 'bitboard' or bitboard_evaluator is None):
        raise ValueError('research_depth_requires_direct_bitboard')
    time_priority = research_depth == 'time'
    # パスで深度を減らさないため、残りの配置回数は現在の空きマス数以下になる。
    maximum_depth = policy.max_depth
    if time_priority:
        maximum_depth = sum(row.count('E') for row in rows)
    elif isinstance(research_depth, int):
        maximum_depth = research_depth
    used_heuristic = False
    if TYPE_CHECKING or __package__:
        from reversi_player import bitboard as bb_mod
        from reversi_player import manual_evaluation as me_mod
    elif (
        (backend == 'bitboard' and root_moves)
        or spec.board_metric is not None
        or spec.endgame_static_empties > 0
    ):
        # 既存の配布物もarrayを使用できるよう、依存の読込は明示設定時に限る。
        import bitboard as bb_mod
        import manual_evaluation as me_mod
    else:
        bb_mod = None
        me_mod = None
    options = _resolve_speed_options(speed_option, speed_options)
    if masked_bitboard_evaluator is not None and (
        backend != 'bitboard'
        or bitboard_evaluator is None
        or not callable(masked_bitboard_evaluator)
        or 'share_leaf_mask' not in options
        or 'unroll_w0_sum' in options
    ):
        raise ValueError('invalid_masked_bitboard_evaluator')
    if (
        options
        and masked_bitboard_evaluator is None
        and (backend != 'bitboard' or bitboard_evaluator is not me_mod._mobility_value)
    ):
        raise ValueError('speed_option_requires_manual_mobility_bitboard')
    share_leaf_mask = 'share_leaf_mask' in options
    skip_leaf_coordinates = 'skip_leaf_coordinates' in options
    reuse_pass_moves = 'reuse_pass_moves' in options
    known_coordinate = 'known_coordinate' in options
    unroll_w0_sum = 'unroll_w0_sum' in options
    if unroll_w0_sum:
        bitboard_evaluator = me_mod._mobility_value_unrolled
    root_snapshot: _Snapshot = (
        bb_mod.BitPosition.from_rows(rows) if backend == 'bitboard' and root_moves else rows
    )
    # パスは連続しない。placement深度の2倍で実際の再帰段数を保持できる。
    lines: list[_PrincipalLine] | None = (
        [()] * (2 * maximum_depth + 1)
        if mode in ('pv', 'root-pv', 'root-pv-line', 'root-rank')
        else None
    )
    prior: _PrincipalLine = ()
    killers: dict[int, list[ai_engine.Move]] = {}
    history: dict[tuple[str, ai_engine.Move], int] = {}
    previous_root: dict[ai_engine.Move, tuple[float, str]] = {}
    current_root: dict[ai_engine.Move, tuple[float, str]] = {}

    def _check() -> int:
        """通常int・単調性を検査し、同じ停止時刻だけを全再帰で使う。"""
        nonlocal previous, stop_requested
        current = now()
        if type(current) is not int or current < previous:
            raise ValueError('invalid_search_clock')
        previous = current
        if current >= stop_deadline:
            stop_requested = current
            raise _SearchInterrupted()
        return current

    def _legal(snapshot: _Snapshot, turn: str) -> ai_engine.LegalMoves:
        """合法手生成の前後で停止を確認する。callback例外は伝播する。"""
        _check()
        moves = (
            _moves(legal_moves_for(snapshot, turn))
            if isinstance(snapshot, tuple)
            else snapshot.legal_moves(turn)
        )
        _check()
        return moves

    def _child_snapshot(snapshot: _Snapshot, turn: str, move: ai_engine.Move) -> _Snapshot:
        """盤面表現に応じて合法手を適用した子盤面を生成する。"""
        if isinstance(snapshot, tuple):
            child = apply_move(snapshot, turn, move)
            ai_engine.validate_position(child, turn)
            return child
        if known_coordinate:
            return snapshot._play_known_coordinate(turn, move)
        return snapshot.play(turn, move)

    def _tt_key(snapshot: _Snapshot, turn: str) -> ai_engine._TTKey:
        """選択したキー方式で局面と手番を識別する。packed/dictはBitboard専用。

        packedは1個の大きな整数を使うと下位ビットの偏りで添字が集中するため、
        BitPositionの実体を経由せず黒白の64bit整数と手番を直接タプルにする。
        TT-2Bの整数キー方式は黒白の64bit整数と手番を可逆な1個の整数へ符号化する。
        """
        if key_mode == 'object':
            return (snapshot, turn)
        if isinstance(snapshot, tuple):
            raise ValueError('packed_tt_key_requires_bitboard')
        if key_mode in ('intkey', 'mixed', 'parallel', 'compact'):
            return snapshot.black | (snapshot.white << 64) | ((1 if turn == 'W' else 0) << 128)
        return (snapshot.black, snapshot.white, turn)

    def _board_metric_for(
        child: _Snapshot,
        turn: str,
        other: str,
        ply: int,
        metric: str,
    ) -> tuple[_BoardMetricKey, int | None]:
        """Ordering用の盤面指標を着手側視点（小さいほど優先）で計算し、再利用可能な合法手マスクも返す。"""
        nonlocal used_heuristic
        assert bb_mod is not None and me_mod is not None
        if metric == 'm1':
            if not isinstance(child, tuple):
                opp_mask = child.legal_mask(other)
                return float(me_mod._count(opp_mask)), opp_mask
            return float(len(_legal(child, other))), None
        if metric == 'm2':
            child_pos = bb_mod.BitPosition.from_rows(child) if isinstance(child, tuple) else child
            return float(me_mod.opponent_potential_mobility(child_pos, turn)), None
        if metric == 'm3':
            if not isinstance(child, tuple):
                opp_mask = child.legal_mask(other)
                return (
                    me_mod._count(opp_mask),
                    me_mod.opponent_potential_mobility(child, turn),
                ), opp_mask
            opp_moves = _legal(child, other)
            child_pos = bb_mod.BitPosition.from_rows(child)
            return (len(opp_moves), me_mod.opponent_potential_mobility(child_pos, turn)), None
        if metric == 'm4':
            child_pos = bb_mod.BitPosition.from_rows(child) if isinstance(child, tuple) else child
            opp_mask = child_pos.legal_mask(other)
            own_mask = child_pos.legal_mask(turn)
            score = me_mod.light_ordering_score(child_pos, turn, own_mask, opp_mask)
            return float(-score), None if isinstance(child, tuple) else opp_mask
        if metric == 'm5':
            if not isinstance(child, tuple):
                opp_mask = child.legal_mask(other)
                if opp_mask == 0 and child.legal_mask(turn) == 0:
                    val = ai_engine._terminal_score(child.disc_difference(turn))
                elif bitboard_evaluator is not None:
                    b_val = bitboard_evaluator(child, other)
                    if not -1.0 <= b_val <= 1.0:
                        raise ValueError('invalid_leaf_value')
                    val = b_val if turn == 'B' else -b_val
                else:
                    b_val = me_mod._mobility_value(child, other)
                    val = b_val if turn == 'B' else -b_val
                return -val, opp_mask
            opp_moves = _legal(child, other)
            if leaf_evaluator is not None:
                val = ai_engine._evaluate_leaf(
                    child, other, turn, opp_moves, turn, _legal, leaf_evaluator
                )
            else:
                val = ai_engine.evaluate_position(child, turn, _legal)
            return -val, None
        # m6: 1手分の追加探索（子盤面を残り深度1で探索）
        saved_heuristic = used_heuristic
        val, _ = _visit(child, other, 1, float('-inf'), float('inf'), ply=ply + 1)
        used_heuristic = saved_heuristic
        return (-val if turn == color else val), None

    def _visit(
        snapshot: _Snapshot,
        turn: str,
        remaining: int,
        alpha: float,
        beta: float,
        known: ai_engine.LegalMoves | None = None,
        ply: int = 0,
        hint: _PrincipalLine = (),
        precomputed_moves: ai_engine.LegalMoves | None = None,
        precomputed_mask: int | None = None,
        reused_pass: bool = False,
    ) -> tuple[float, ai_engine.Move | None]:
        """root順と厳密改善を保つAlpha-Beta。実呼出しを中断前に計数する。"""
        nonlocal nodes, leaves, passes, cutoffs, used_heuristic, profile_key_ns
        nodes += 1
        _check()
        if lines is not None:
            lines[ply] = ()
        key: ai_engine._TTKey | None = None
        index_slot = 0
        window = None
        tt_move: ai_engine.Move | None = None
        if table is not None and known is None:
            use_value = tt_value_reuse and remaining >= min_probe_depth
            use_move = tt_move_ordering and remaining >= min_probe_depth
            use_store = remaining >= min_store_depth
            if use_value or use_move or use_store:
                if profile:
                    key_started = time.perf_counter_ns()
                key = _tt_key(snapshot, turn)
                if profile:
                    profile_key_ns += time.perf_counter_ns() - key_started
                index_slot = table.index(key)
                if use_value:
                    cached = table.probe(index_slot, key, remaining, alpha, beta)
                    _check()
                    if cached is not None:
                        return cached, None
                    window = (alpha, beta)
                elif use_store:
                    window = (alpha, beta)
                if use_move:
                    move_started = (
                        time.perf_counter_ns() if profile and hash_move_stats is not None else 0
                    )
                    if tt_iteration_reuse:
                        tt_move = table.move_for(index_slot, key)
                    else:
                        tt_move = table.move_for(index_slot, key, depth=remaining)
                    if hash_move_stats is not None:
                        hash_move_stats.lookups += 1
                        if tt_move is not None:
                            hash_move_stats.hits += 1
                            entry_depth = table.last_move_depth()
                            if entry_depth is not None and entry_depth != remaining:
                                hash_move_stats.cross_iteration_hits += 1
                            else:
                                hash_move_stats.same_iteration_hits += 1
                        if profile and move_started:
                            hash_move_stats.lookup_ns += time.perf_counter_ns() - move_started
        leaf_mask: int | None = None
        if (
            remaining == 0
            and (share_leaf_mask or skip_leaf_coordinates)
            and not isinstance(snapshot, tuple)
            and known is None
            and tt_move is None
        ):
            leaf_mask = precomputed_mask
            if leaf_mask is None:
                _check()
                leaf_mask = snapshot.legal_mask(turn)
                moves = (
                    bb_mod.legal_moves_from_mask(leaf_mask)
                    if share_leaf_mask and not skip_leaf_coordinates
                    else ()
                )
                _check()
            else:
                moves = precomputed_moves if precomputed_moves is not None else ()
            has_moves = bool(leaf_mask)
        else:
            if reused_pass:
                # 再列挙を省いた場合も、もとの探索中断確認の位置を保つ。
                _check()
                _check()
            moves = (
                known
                if known is not None
                else precomputed_moves
                if precomputed_moves is not None
                else _legal(snapshot, turn)
            )
            has_moves = bool(moves)
        if hash_move_stats is not None and tt_move is not None:
            if tt_move in moves:
                hash_move_stats.legal += 1
            else:
                hash_move_stats.illegal += 1
                tt_move = None
        other = 'W' if turn == 'B' else 'B'
        pass_moves: ai_engine.LegalMoves | None = None
        if reuse_pass_moves and remaining > 0 and not has_moves:
            pass_moves = _legal(snapshot, other)
        if remaining == 0 or (
            not has_moves
            and not (pass_moves if pass_moves is not None else _legal(snapshot, other))
        ):
            _check()
            if bitboard_evaluator is not None and not isinstance(snapshot, tuple):
                other_has_moves = True
                if not has_moves:
                    if pass_moves is None:
                        other_has_moves = bool(_legal(snapshot, other))
                    else:
                        _check()
                        other_has_moves = bool(pass_moves)
                        _check()
                if not other_has_moves:
                    value = ai_engine._terminal_score(snapshot.disc_difference(color))
                else:
                    if time_priority:
                        used_heuristic = True
                    if masked_bitboard_evaluator is not None and leaf_mask is not None:
                        black_value = masked_bitboard_evaluator(snapshot, turn, leaf_mask)
                    elif share_leaf_mask and leaf_mask is not None:
                        black_value = (
                            me_mod._mobility_value_from_mask_unrolled(snapshot, turn, leaf_mask)
                            if unroll_w0_sum
                            else me_mod._mobility_value_from_mask(snapshot, turn, leaf_mask)
                        )
                    else:
                        black_value = bitboard_evaluator(snapshot, turn)
                    if not -1.0 <= black_value <= 1.0:
                        raise ValueError('invalid_leaf_value')
                    value = black_value if color == 'B' else -black_value
            else:
                leaf_legal: ai_engine.LegalMovesFor = _legal
                if isinstance(snapshot, tuple):
                    evaluation_rows = snapshot
                else:
                    evaluation_rows = snapshot.to_rows()

                    def _legal_at_leaf(
                        _rows: ai_engine.BoardRows, leaf_turn: str
                    ) -> ai_engine.LegalMoves:
                        """この葉のBitboardから合法手を返す。評価は従来の行を読む。"""
                        return _legal(snapshot, leaf_turn)

                    leaf_legal = _legal_at_leaf

                value = (
                    ai_engine.evaluate_position(evaluation_rows, color, leaf_legal)
                    if leaf_evaluator is None
                    else ai_engine._evaluate_leaf(
                        evaluation_rows, turn, color, moves, other, leaf_legal, leaf_evaluator
                    )
                )
            leaves += 1
            _check()
            if table is not None and key is not None and remaining >= min_store_depth:
                table.store(index_slot, key, remaining, value, None)
                _check()
            return value, None
        if not moves:
            _check()
            passes += 1
            pass_hint = hint[1:] if hint and hint[0] is None else ()
            value, _ = _visit(
                snapshot,
                other,
                remaining,
                alpha,
                beta,
                ply=ply + 1,
                hint=pass_hint,
                precomputed_moves=pass_moves,
                reused_pass=pass_moves is not None,
            )
            if lines is not None:
                lines[ply] = (None,) + lines[ply + 1]
            _check()
            if table is not None and key is not None and remaining >= min_store_depth:
                table.store(index_slot, key, remaining, value, window)
                _check()
            return value, None

        is_root = known is not None
        endgame_static = False
        if spec.endgame_static_empties > 0:
            if isinstance(snapshot, tuple):
                empties_left = sum(row.count('E') for row in snapshot)
            else:
                assert me_mod is not None
                empties_left = 64 - me_mod._count(snapshot.black | snapshot.white)
            endgame_static = empties_left <= spec.endgame_static_empties
        apply_board = (
            ordered
            and not endgame_static
            and spec.board_metric is not None
            and remaining >= spec.min_remaining
            and ((is_root and spec.apply_root) or (not is_root and spec.apply_internal))
        )
        prior_killers = (
            killers.get(ply, [])
            if ordered and not is_root and not endgame_static and spec.use_killer
            else []
        )
        entry_alpha, entry_beta = alpha, beta
        maximizing = turn == color
        best = float('-inf') if maximizing else float('inf')
        selected: ai_engine.Move | None = None
        preferred = hint[0] if hint else None
        position = -1
        total_moves = len(moves)

        def _record_cutoff(move: ai_engine.Move, index: int, *, eager: bool) -> None:
            """βカット時の統計・Killer・Historyを更新する。"""
            nonlocal cutoffs
            cutoffs += 1
            if not is_root and not endgame_static:
                if spec.use_killer:
                    current = killers.setdefault(ply, [])
                    if move in current:
                        current.remove(move)
                    current.insert(0, move)
                    del current[2:]
                if spec.use_history:
                    key_history = (turn, move)
                    history[key_history] = min(
                        1_000_000, history.get(key_history, 0) + remaining * remaining
                    )
            if ordering_stats is not None:
                ordering_stats.first_cutoffs += index == 0
                if eager:
                    ordering_stats.eager_cutoffs += 1

        def _explore_one(
            index: int,
            move: ai_engine.Move,
            pre_child: _Snapshot | None,
            pre_mask: int | None,
            *,
            eager: bool = False,
        ) -> bool:
            """1手を探索し、根同点再探索・診断更新を行い、カット時はTrueを返す。"""
            nonlocal alpha, beta, best, selected
            _check()
            root_action = root_action_trace is not None and ply == 0 and is_root
            if root_action:
                action_start_ns = previous
                action_nodes, action_leaves = nodes, leaves
                action_alpha, action_beta = alpha, beta
            if pre_child is not None and reuse_ordering_children:
                child = pre_child
                if ordering_stats is not None:
                    ordering_stats.children_reused += 1
            else:
                child = _child_snapshot(snapshot, turn, move)
            _check()
            pre_moves: ai_engine.LegalMoves | None = None
            if pre_mask is not None and reuse_ordering_children:
                if not (
                    skip_leaf_coordinates
                    and remaining == 1
                    and (min_probe_depth > 0 or (share_leaf_mask and table is None))
                ):
                    pre_moves = bb_mod.legal_moves_from_mask(pre_mask)
                if ordering_stats is not None:
                    ordering_stats.legal_masks_reused += 1
            child_hint = hint[1:] if move == preferred and mode != 'root-pv' else ()
            try:
                value, _ = _visit(
                    child,
                    other,
                    remaining - 1,
                    alpha,
                    beta,
                    ply=ply + 1,
                    hint=child_hint,
                    precomputed_moves=pre_moves,
                    precomputed_mask=pre_mask if reuse_ordering_children else None,
                )
                _check()
                # 根で行・列順が先の候補はfail-low同値を全窓で確定する。
                if (
                    is_root
                    and spec.reorders_root
                    and remaining > 1
                    and selected is not None
                    and (move[1], move[0]) < (selected[1], selected[0])
                    and value == best
                ):
                    value, _ = _visit(
                        child,
                        other,
                        remaining - 1,
                        float('-inf'),
                        float('inf'),
                        ply=ply + 1,
                        hint=child_hint,
                        precomputed_moves=pre_moves,
                        precomputed_mask=pre_mask if reuse_ordering_children else None,
                    )
                    _check()
            except _SearchInterrupted:
                if root_action and root_action_trace is not None:
                    root_action_trace.append(
                        RootActionIteration(
                            remaining,
                            move,
                            False,
                            max(0, previous - command_received_ns),
                            max(0, previous - action_start_ns),
                            nodes - action_nodes,
                            leaves - action_leaves,
                            None,
                            None,
                        )
                    )
                raise
            if root_action and root_action_trace is not None:
                bound = (
                    'UPPER'
                    if value <= action_alpha
                    else 'LOWER'
                    if value >= action_beta
                    else 'EXACT'
                )
                root_action_trace.append(
                    RootActionIteration(
                        remaining,
                        move,
                        True,
                        max(0, previous - command_received_ns),
                        max(0, previous - action_start_ns),
                        nodes - action_nodes,
                        leaves - action_leaves,
                        value,
                        bound,
                    )
                )
            if is_root and mode == 'root-rank':
                current_root[move] = (
                    value,
                    'UPPER' if value <= alpha else 'LOWER' if value >= beta else 'EXACT',
                )
            if (
                (maximizing and value > best)
                or (not maximizing and value < best)
                or (
                    is_root
                    and spec.reorders_root
                    and value == best
                    and selected is not None
                    and (move[1], move[0]) < (selected[1], selected[0])
                )
            ):
                best, selected = value, move
                if lines is not None:
                    lines[ply] = (move,) + lines[ply + 1]
            if maximizing:
                alpha = max(alpha, best)
            else:
                beta = min(beta, best)
            if alpha >= beta and index + 1 < total_moves:
                _record_cutoff(move, index, eager=eager)
                return True
            return False

        eager_moves: tuple[ai_engine.Move, ...] = ()
        eager_list: list[ai_engine.Move] = []
        if is_root and preferred_root:
            eager_list.extend(m for m in preferred_root if m in moves and m not in eager_list)
        if (
            tt_move_ordering
            and tt_move is not None
            and tt_move in moves
            and tt_move not in eager_list
        ):
            eager_list.append(tt_move)
            if hash_move_stats is not None:
                hash_move_stats.duplicate_moves_avoided += 1
        if spec.eager_killer and prior_killers:
            eager_list.extend(k for k in prior_killers if k in moves and k not in eager_list)
        if eager_list:
            eager_moves = tuple(eager_list)
            if ordering_stats is not None:
                ordering_stats.eager_attempts += 1
            for eager_idx, eager_move in enumerate(eager_moves):
                is_tt_eager = eager_idx == 0 and tt_move is not None and eager_move == tt_move
                if is_tt_eager and hash_move_stats is not None:
                    hash_move_stats.first_explored += 1
                if _explore_one(eager_idx, eager_move, None, None, eager=True):
                    if is_tt_eager and hash_move_stats is not None:
                        hash_move_stats.first_cutoffs += 1
                    _check()
                    if table is not None and key is not None and remaining >= min_store_depth:
                        table.store(index_slot, key, remaining, best, window, selected)
                        _check()
                    return best, selected

        remaining_moves: ai_engine.LegalMoves = (
            tuple(m for m in moves if m not in eager_moves) if eager_moves else moves
        )
        if remaining_moves:
            order_started = time.perf_counter_ns() if ordering_stats is not None else 0
            sequence = sorted(
                remaining_moves,
                key=(
                    (lambda m: (m[1], m[0]))
                    if is_root or not ordered
                    else (
                        lambda m: (
                            m not in _CORNERS,
                            -ai_engine.POSITION_WEIGHTS[m[1]][m[0]],
                            m[1],
                            m[0],
                        )
                    )
                ),
            )
            ordered_entries: list[tuple[ai_engine.Move, _Snapshot | None, int | None]]
            if apply_board and spec.board_metric is not None:
                scored_entries: list[
                    tuple[
                        tuple[int, int | _BoardMetricKey, int | _BoardMetricKey, int],
                        ai_engine.Move,
                        _Snapshot,
                        int | None,
                    ]
                ] = []
                for static_idx, move in enumerate(sequence):
                    _check()
                    child = _child_snapshot(snapshot, turn, move)
                    _check()
                    metric_key, opp_mask = _board_metric_for(
                        child, turn, other, ply, spec.board_metric
                    )
                    if ordering_stats is not None:
                        ordering_stats.board_evals += 1
                    killer_rank = (
                        prior_killers.index(move) if prior_killers and move in prior_killers else 2
                    )
                    hist_rank = (
                        -history.get((turn, move), 0)
                        if not is_root and not endgame_static and spec.use_history
                        else 0
                    )
                    sort_key: tuple[int, int | _BoardMetricKey, int | _BoardMetricKey, int] = (
                        (killer_rank, hist_rank, metric_key, static_idx)
                        if spec.history_before_board
                        else (killer_rank, metric_key, hist_rank, static_idx)
                    )
                    scored_entries.append((sort_key, move, child, opp_mask))
                scored_entries.sort(key=lambda item: item[0])
                if is_root and spec.root_hint_first and preferred is not None:
                    for item_index, item in enumerate(scored_entries):
                        if item[1] == preferred:
                            if item_index:
                                scored_entries.insert(0, scored_entries.pop(item_index))
                            break
                ordered_entries = [(item[1], item[2], item[3]) for item in scored_entries]
            else:
                if (
                    ordered
                    and not is_root
                    and not endgame_static
                    and (prior_killers or spec.use_history)
                ):
                    sequence.sort(
                        key=lambda m: (
                            prior_killers.index(m) if prior_killers and m in prior_killers else 2,
                            -history.get((turn, m), 0) if spec.use_history else 0,
                        )
                    )
                if is_root and mode == 'root-rank' and prior:
                    # 前回の正確な根値だけを順位付けし、境界値同士は既存順を維持する。
                    sequence.sort(
                        key=lambda m: (
                            0 if m == prior[0] else 1,
                            0 if previous_root.get(m, (0.0, 'UNKNOWN'))[1] == 'EXACT' else 1,
                            -previous_root[m][0]
                            if m in previous_root and previous_root[m][1] == 'EXACT'
                            else 0.0,
                        )
                    )
                # 根は行・列順を維持する。旧主変化と一致する内部の合法手だけを優先する。
                promote = (
                    not is_root
                    and mode in ('pv', 'root-pv-line')
                    or (is_root and (mode in ('root-pv', 'root-pv-line') or spec.root_hint_first))
                )
                if promote and preferred is not None and preferred in sequence:
                    position = sequence.index(preferred)
                    if position:
                        sequence.insert(0, sequence.pop(position))
                ordered_entries = [(m, None, None) for m in sequence]

            if ordering_stats is not None:
                delta_ns = time.perf_counter_ns() - order_started
                ordering_stats.ordering_ns += delta_ns
                ordering_stats.ordering_nodes += 1
                if is_root:
                    ordering_stats.root_ordering_ns += delta_ns
                else:
                    ordering_stats.internal_ordering_ns += delta_ns
                ordering_stats.pv_candidates += not is_root and preferred is not None
                ordering_stats.pv_legal += position >= 0
                ordering_stats.pv_promoted += position > 0
            _check()
            offset = len(eager_moves)
            for rel_index, (move, pre_child, pre_mask) in enumerate(ordered_entries):
                if _explore_one(offset + rel_index, move, pre_child, pre_mask):
                    break
        if ordering_stats is not None and position >= 0 and entry_alpha < best < entry_beta:
            ordering_stats.pv_exact_nodes += 1
            ordering_stats.pv_exact_best += selected == preferred
        _check()
        if table is not None and key is not None and remaining >= min_store_depth:
            table.store(index_slot, key, remaining, best, window, selected)
            _check()
        return best, selected

    if single_move_fast and len(root_moves) == 1:
        return TimedResult(
            root_moves[0],
            None,
            0,
            0,
            nodes,
            leaves,
            passes,
            cutoffs,
            'single_legal_move',
            stop_deadline,
            None,
        )
    prior_best: ai_engine.Move | None = None
    last_iteration_elapsed_ns = 0
    if root_moves:
        for depth in range(1, maximum_depth + 1):
            used_heuristic = False
            current_root = {}
            before_nodes, before_leaves = nodes, leaves
            try:
                if _check() >= start_deadline:
                    reason = 'new_depth_deadline'
                    break
                if (
                    predictive_factor is not None
                    and depth > 1
                    and last_iteration_elapsed_ns > 0
                    and previous + int(last_iteration_elapsed_ns * predictive_factor)
                    > start_deadline
                ):
                    reason = 'predicted_depth_deadline'
                    break
                if capacity and table is None:
                    init_started = time.perf_counter_ns() if profile else 0
                    table = ai_engine._TranspositionTable(
                        capacity,
                        tt_stats,
                        key_mode=key_mode,
                        replacement=replacement,
                        ways=tt_ways_value,
                        min_probe_depth=min_probe_depth,
                        min_store_depth=min_store_depth,
                        profile=profile,
                    )
                    if profile and tt_stats is not None:
                        tt_stats.init_ns += time.perf_counter_ns() - init_started
                    _check()
                iteration_start = previous
                started = depth
                root_hint = (
                    (prior_best,) if spec.root_hint_first and prior_best is not None else prior
                )
                value, move = _visit(
                    root_snapshot,
                    color,
                    depth,
                    float('-inf'),
                    float('inf'),
                    root_moves,
                    hint=root_hint,
                )
            except _SearchInterrupted:
                reason = 'time_limit'
            else:
                # 部分root値やfail-low同値で完了結果を書き換えない。
                chosen, exact_value, completed = move, value, depth
                prior_best = chosen
                last_iteration_elapsed_ns = previous - iteration_start
                if time_priority and not used_heuristic:
                    # 完了した根の値は終局値とそれに由来する枝刈りの境界だけで確定した。
                    reason = 'terminal_depth_completed'
                if lines is not None:
                    prior = lines[0]
                    if mode == 'root-rank':
                        previous_root = current_root.copy()
                    if ordering_stats is not None:
                        ordering_stats.completed_lines.append(prior)
            if iterations is not None and started == depth:
                settled = completed == depth
                iterations.append(
                    Iteration(
                        depth,
                        settled,
                        previous - iteration_start,
                        nodes - before_nodes,
                        leaves - before_leaves,
                        exact_value if settled else None,
                        chosen if settled else None,
                    )
                )
            if reason in ('time_limit', 'terminal_depth_completed'):
                break
    if profile and tt_stats is not None:
        tt_stats.key_ns += profile_key_ns
    return TimedResult(
        chosen,
        exact_value,
        completed,
        started,
        nodes,
        leaves,
        passes,
        cutoffs,
        reason,
        stop_deadline,
        stop_requested,
    )


class TimedSelector:
    """コマンド受付時刻だけを受け渡すselector。実Boardを所有しない。"""

    def __init__(
        self,
        legal_moves_for: ai_engine.LegalMovesFor,
        apply_move: ai_engine.ApplyMove,
        policy: ResponsePolicy,
        *,
        limit_ns: int | None = None,
        ordered: bool = True,
        leaf_evaluator: ai_engine.LeafEvaluator | None = None,
        tt_capacity: int = 0,
        move_ordering: str = 'static',
        board_backend: str = 'array',
        bitboard_evaluator: BitboardEvaluator | None = None,
        tt_move_ordering: bool = False,
    ) -> None:
        """純粋callbackと設定を保持し、呼出しごとの結果は置き換える。"""
        self._legal, self._apply, self._policy = legal_moves_for, apply_move, policy
        self._limit_ns, self._ordered = limit_ns, ordered
        self._leaf_evaluator = leaf_evaluator
        self._bitboard_evaluator = bitboard_evaluator
        self._tt_capacity = ai_engine.validate_tt_capacity(tt_capacity)
        self._move_ordering = validate_move_ordering(move_ordering, ordered, self._tt_capacity)
        self._board_backend = validate_board_backend(
            board_backend, ordered, self._move_ordering, self._tt_capacity
        )
        if type(tt_move_ordering) is not bool:
            raise ValueError('invalid_tt_move_ordering')
        self._tt_move_ordering = tt_move_ordering
        self._received: int | None = None
        self.result: TimedResult | None = None

    def begin(self, received_ns: int) -> None:
        """受付ごとに前コマンドの結果と起点を破棄する。"""
        self._received, self.result = received_ns, None

    def select(
        self,
        rows: ai_engine.BoardRows,
        color: str,
        moves: ai_engine.LegalMoves,
        *,
        tt_stats: ai_engine.TTDiagnostics | None = None,
        iterations: list[Iteration] | None = None,
    ) -> ai_engine.Move | None:
        """単一期限で探索する。例外でも前回起点を次回へ持ち越さない。"""
        self.result = None
        received = time.perf_counter_ns() if self._received is None else self._received
        try:
            self.result = search_iterative(
                rows,
                color,
                moves,
                self._legal,
                self._apply,
                command_received_ns=received,
                policy=self._policy,
                limit_ns=self._limit_ns,
                ordered=self._ordered,
                leaf_evaluator=self._leaf_evaluator,
                tt_capacity=self._tt_capacity,
                tt_stats=tt_stats,
                iterations=iterations,
                move_ordering=self._move_ordering,
                board_backend=self._board_backend,
                bitboard_evaluator=self._bitboard_evaluator,
                tt_move_ordering=self._tt_move_ordering,
            )
            return self.result.move
        finally:
            self._received = None
