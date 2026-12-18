"""リバーシAIの着手選択を行う。盤面規則や入出力には依存しない。"""

from __future__ import annotations

from array import array
import random
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Optional, Tuple, Union

if TYPE_CHECKING:
    from typing import TypeAlias

# 型エイリアスの右辺は実行されるため、Python 3.7でも評価できる表記を使う。
BoardRows: TypeAlias = Tuple[str, ...]
Move: TypeAlias = Tuple[int, int]
LegalMoves: TypeAlias = Tuple[Move, ...]
MoveSelector: TypeAlias = Callable[[BoardRows, str, LegalMoves], Optional[Move]]
LegalMovesFor: TypeAlias = Callable[[BoardRows, str], LegalMoves]
ApplyMove: TypeAlias = Callable[[BoardRows, str, Move], BoardRows]
LeafEvaluator: TypeAlias = Callable[[BoardRows, str], float]

POSITION_WEIGHTS = (
    (120, -20, 20, 5, 5, 20, -20, 120),
    (-20, -40, -5, -5, -5, -5, -40, -20),
    (20, -5, 15, 3, 3, 15, -5, 20),
    (5, -5, 3, 3, 3, 3, -5, 5),
    (5, -5, 3, 3, 3, 3, -5, 5),
    (20, -5, 15, 3, 3, 15, -5, 20),
    (-20, -40, -5, -5, -5, -5, -40, -20),
    (120, -20, 20, 5, 5, 20, -20, 120),
)


def select_move(rows: BoardRows, color: str, legal_moves: LegalMoves) -> Move | None:
    """順序付き合法手の複製をshuffleし、先頭の座標を返す。

    rowsとcolorは将来の選択方式と共通の入力契約として受け取る。
    入力は変更せず、候補が空なら乱数を消費せずNoneを返す。
    """
    candidates = list(legal_moves)
    if not candidates:
        return None

    random.shuffle(candidates)
    return candidates[0]


def select_positional_move(rows: BoardRows, color: str, legal_moves: LegalMoves) -> Move | None:
    """着手先の固定位置重みを比較し、同点は(y, x)昇順で返す。

    ``legal_moves``はBoardが列挙した完全な合法手集合とする。盤面・候補・乱数状態は変更しない。
    空候補ではNoneを返し、重みは学習済みではない暫定的な人手設定を使う。
    """
    if not legal_moves:
        return None

    return min(
        legal_moves,
        key=lambda move: (-POSITION_WEIGHTS[move[1]][move[0]], move[1], move[0]),
    )


_CORNERS = ((0, 0), (7, 0), (0, 7), (7, 7))


def validate_position(rows: BoardRows, color: str) -> None:
    """通常tupleの8×8 B/W/E snapshotと通常strのB/Wを検査する。

    callbackと評価で同じ値域を使用し、違反はValueErrorにする。
    盤面の到達可能性や過去の手番はこの静的snapshot境界では検査しない。
    """
    if (
        type(rows) is not tuple
        or len(rows) != 8
        or any(
            type(row) is not str or len(row) != 8 or any(cell not in 'BWE' for cell in row)
            for row in rows
        )
    ):
        raise ValueError('invalid_board_rows')
    if type(color) is not str or color not in ('B', 'W'):
        raise ValueError('invalid_color')


@dataclass(frozen=True)
class _PositionFeatures:
    """固定視点の整数特徴と終局判定。外部の勝ち点率や探索予算ではない。"""

    corner_difference: int
    mobility_difference: int
    position_difference: int
    disc_difference: int
    terminal: bool

    @property
    def normalized(self) -> tuple[float, float, float]:
        """角・mobility・位置を固定分母で正規化して返す。"""
        return (
            self.corner_difference / 4,
            self.mobility_difference / 64,
            self.position_difference / 696,
        )

    @property
    def contributions(self) -> tuple[float, float, float]:
        """非終局式の3項の寄与を診断用に返す。終局得点とは区別する。"""
        return (
            10.0 * self.corner_difference,
            40 * self.mobility_difference / 64,
            20 * self.position_difference / 696,
        )


def _effective_position_weights(rows: BoardRows) -> tuple[tuple[int, ...], ...]:
    """角の二重加点と取得後の隣接負点を除いた独立の表を作る。"""
    weights = [list(row) for row in POSITION_WEIGHTS]
    for x, y in _CORNERS:
        weights[y][x] = 0
        if rows[y][x] != 'E':
            adjacent_x, adjacent_y = (1 if x == 0 else 6), (1 if y == 0 else 6)
            for nx, ny in ((adjacent_x, y), (x, adjacent_y), (adjacent_x, adjacent_y)):
                weights[ny][nx] = 0
    return tuple(tuple(row) for row in weights)


def _extract_features(
    rows: BoardRows, viewpoint: str, legal_moves_for: LegalMovesFor
) -> _PositionFeatures:
    """両色の完全合法手数と盤面を観測し、固定視点の整数特徴を返す。

    callbackはstatelessで盤面を変更せず完全な合法手tupleを返す契約とする。
    callbackの故障は呼出側へ伝播し、不完全な結果を補完しない。
    """
    validate_position(rows, viewpoint)
    opponent = 'W' if viewpoint == 'B' else 'B'
    own_moves = legal_moves_for(rows, viewpoint)
    opponent_moves = legal_moves_for(rows, opponent)
    weights = _effective_position_weights(rows)
    corner_difference = sum(
        (rows[y][x] == viewpoint) - (rows[y][x] == opponent) for x, y in _CORNERS
    )
    position_difference = sum(
        weights[y][x] * ((cell == viewpoint) - (cell == opponent))
        for y, row in enumerate(rows)
        for x, cell in enumerate(row)
    )
    return _PositionFeatures(
        corner_difference,
        len(own_moves) - len(opponent_moves),
        position_difference,
        sum(row.count(viewpoint) - row.count(opponent) for row in rows),
        not own_moves and not opponent_moves,
    )


def _terminal_score(difference: int) -> float:
    """Phase 5の根視点の確定勝敗と石差を返す。"""
    if difference > 0:
        return float(1000 + difference)
    if difference < 0:
        return float(-1000 + difference)
    return 0.0


def _score_features(features: _PositionFeatures) -> float:
    """確定勝敗を優先し、非終局は整数分子を一度だけfloatへ変換する。"""
    if features.terminal:
        return _terminal_score(features.disc_difference)

    # 40*c/4 + 40*m/64 + 20*p/696 と同値。同じ有理数の丸め方を統一する。
    numerator = (
        6960 * features.corner_difference
        + 435 * features.mobility_difference
        + 20 * features.position_difference
    )
    return numerator / 696


def evaluate_position(rows: BoardRows, viewpoint: str, legal_moves_for: LegalMovesFor) -> float:
    """指定色の固定視点で盤面価値を返す。盤面・乱数・標準出力は変更しない。

    両色に合法手がなければ終局。一方だけのパスは非終局として採点する。
    非終局の絶対値は100以下で、勝敗確定値はその範囲を超える。
    この得点は勝率ではなく、人手で固定した候補比較用の値である。
    """
    return _score_features(_extract_features(rows, viewpoint, legal_moves_for))


def _evaluate_leaf(
    rows: BoardRows,
    turn: str,
    root: str,
    moves: LegalMoves,
    opponent: str,
    legal_moves_for: LegalMovesFor,
    evaluate: LeafEvaluator,
) -> float:
    """終局を確定し、非終局の黒視点値を根視点に一度だけ変換する。"""
    if not moves and not legal_moves_for(rows, opponent):
        return _terminal_score(
            sum(row.count(root) - row.count('W' if root == 'B' else 'B') for row in rows)
        )
    value = evaluate(rows, turn)
    if not -1.0 <= value <= 1.0:
        raise ValueError('invalid_leaf_value')
    return value if root == 'B' else -value


def make_one_ply_selector(legal_moves_for: LegalMovesFor, apply_move: ApplyMove) -> MoveSelector:
    """statelessなルールcallback2個を保持する決定的な3引数selectorを作る。"""

    def _select_one_ply(rows: BoardRows, color: str, legal_moves: LegalMoves) -> Move | None:
        """各候補を仮着手してroot色で採点し、同点は(y,x)順で選ぶ。

        rootの完全な合法手集合はBoardが保証する。空候補ではcallbackを呼ばない。
        仮着手は新snapshotを返す契約で、実Boardの確定着手はこの関数では行わない。
        """
        if not legal_moves:
            return None
        validate_position(rows, color)
        return min(
            legal_moves,
            key=lambda move: (
                -evaluate_position(apply_move(rows, color, move), color, legal_moves_for),
                move[1],
                move[0],
            ),
        )

    return _select_one_ply


DEFAULT_SEARCH_DEPTH = 2
MAX_SEARCH_DEPTH = 4
SEARCH_COUNTING_DEFINITION = 'minimax-call-v1'


@dataclass(frozen=True)
class SearchResult:
    """root視点の最善値・着手と、1探索だけの参考計数を保持する。

    depthはplacement ply。moveは深度0またはroot合法手なしならNone。
    nodesはroot/leaf/pass後も含む再帰呼出し数、leavesは評価返却数、
    passesは深度が残る非終局でパス辺を実際にたどった回数。
    正式trace4の予算・計数証拠ではない。
    """

    move: Move | None
    value: float
    depth: int
    nodes: int
    leaves: int
    passes: int


def _validate_search_depth(depth: int, minimum: int) -> None:
    """浅い参照探索の通常int深度を検査し、boolや範囲外はValueErrorにする。"""
    if type(depth) is not int or not minimum <= depth <= MAX_SEARCH_DEPTH:
        raise ValueError('invalid_search_depth')


def _run_minimax(
    rows: BoardRows,
    color: str,
    depth: int,
    legal_moves_for: LegalMovesFor,
    apply_move: ApplyMove,
    root_moves: LegalMoves,
    leaf_evaluator: LeafEvaluator | None = None,
) -> SearchResult:
    """完全なroot候補から全木を探索する。入力検査は公開入口が担当する。"""
    nodes = leaves = passes = 0

    def _visit(
        snapshot: BoardRows,
        turn: str,
        remaining: int,
        known_moves: LegalMoves | None = None,
    ) -> tuple[float, Move | None]:
        """root固定視点で最大化/最小化し、パスでは残placement数を保つ。"""
        nonlocal nodes, leaves, passes
        nodes += 1
        moves = legal_moves_for(snapshot, turn) if known_moves is None else known_moves
        other = 'W' if turn == 'B' else 'B'
        if remaining == 0 or (not moves and not legal_moves_for(snapshot, other)):
            leaves += 1
            if leaf_evaluator is None:
                return evaluate_position(snapshot, color, legal_moves_for), None
            return _evaluate_leaf(
                snapshot, turn, color, moves, other, legal_moves_for, leaf_evaluator
            ), None
        if not moves:
            passes += 1
            value, _ = _visit(snapshot, other, remaining)
            return value, None

        maximizing = turn == color
        best_value = float('-inf') if maximizing else float('inf')
        best_move = None
        for move in sorted(moves, key=lambda candidate: (candidate[1], candidate[0])):
            value, _ = _visit(apply_move(snapshot, turn, move), other, remaining - 1)
            # 厳密に改善した場合だけ更新し、同点の先頭(y,x)を保持する。
            if (maximizing and value > best_value) or (not maximizing and value < best_value):
                best_value, best_move = value, move
        return best_value, best_move

    value, move = _visit(rows, color, depth, root_moves)
    return SearchResult(move, value, depth, nodes, leaves, passes)


def search_minimax(
    rows: BoardRows,
    color: str,
    depth: int,
    legal_moves_for: LegalMovesFor,
    apply_move: ApplyMove,
    *,
    leaf_evaluator: LeafEvaluator | None = None,
) -> SearchResult:
    """通常intの深度0〜4で剪定なしMinimaxを行い、不変の診断値を返す。

    root色の評価視点を保ち、相手は最小化する。rootパスでも残深度を
    減らさず後続価値を探索するが、返却moveはNone。深度0は評価のみ。
    snapshot/色/深度の違反はValueError、callbackの例外は伝播する。
    入力・実Board・乱数・stdout/stderrを変更せず、自動保存もしない。
    """
    _validate_search_depth(depth, 0)
    validate_position(rows, color)
    return _run_minimax(
        rows,
        color,
        depth,
        legal_moves_for,
        apply_move,
        legal_moves_for(rows, color),
        leaf_evaluator,
    )


def make_minimax_selector(
    legal_moves_for: LegalMovesFor,
    apply_move: ApplyMove,
    *,
    depth: int = DEFAULT_SEARCH_DEPTH,
) -> MoveSelector:
    """通常int深度1〜4の決定的selectorを作る。既定は固定深度2。

    callbackは完全な合法手と独立した新snapshotを返す契約。実盤面への
    bound methodを渡さない。時間中断やfallbackはこの参照実装に含めない。
    """
    _validate_search_depth(depth, 1)

    def _select_minimax(rows: BoardRows, color: str, legal_moves: LegalMoves) -> Move | None:
        """Boardの完全候補から選び、空候補ではcallbackなしNoneを返す。"""
        if not legal_moves:
            return None
        validate_position(rows, color)
        return _run_minimax(rows, color, depth, legal_moves_for, apply_move, legal_moves).move

    return _select_minimax


@dataclass(frozen=True)
class AlphaBetaResult(SearchResult):
    """参照と同じ実呼出し計数に、兄弟を省略した節点数を加える。"""

    cutoffs: int


TT_CAPACITY_ENV = 'REVERSI_TT_CAPACITY'
MAX_TT_CAPACITY = 1_048_576
TT_KEY_MODES = ('object', 'packed', 'dict', 'light', 'intkey', 'mixed', 'parallel', 'compact')
TT2B_KEY_MODES = ('light', 'intkey', 'mixed', 'parallel', 'compact')
_TT_BOARD_MASK = (1 << 64) - 1
_TT_SIDE_SHIFT = 128
_TT_BOUND_CODES = {'EXACT': 0, 'LOWER': 1, 'UPPER': 2}
_TT_BOUND_NAMES = ('EXACT', 'LOWER', 'UPPER')
TT_REPLACEMENTS = ('tt1', 'always', 'depth', 'newest', 'depth_newest')
TT_DEPTH_THRESHOLD_MAX = 12
# depth+新しさ方式で、この回数以上保存されなかった古いエントリは深さに関係なく置換する。
_TT_AGE_LIMIT = 2048
# 行tupleとBitPositionの双方を、手番と組にした不変キー、またはBitboard由来の整数キーとして扱う。
_TTKey: TypeAlias = Union[Tuple[object, ...], int]


def validate_tt_capacity(value: object) -> int:
    """0か2の累乗を受け付け、固定長表の容量を制限する。"""
    if type(value) is not int or not 0 <= value <= MAX_TT_CAPACITY or value & (value - 1):
        raise ValueError('invalid_tt_capacity')
    return value


def validate_tt_options(
    key_mode: object,
    replacement: object,
    ways: object,
    min_probe_depth: object,
    min_store_depth: object,
    profile: object,
) -> tuple[str, str, int, int, int, bool]:
    """TT-2のキー方式・置換方針・way数・適用深度・計測フラグを検査して返す。"""
    if not isinstance(key_mode, str) or key_mode not in TT_KEY_MODES:
        raise ValueError('invalid_tt_key_mode')
    if not isinstance(replacement, str) or replacement not in TT_REPLACEMENTS:
        raise ValueError('invalid_tt_replacement')
    if type(ways) is not int or ways not in (1, 2):
        raise ValueError('invalid_tt_ways')
    if type(min_probe_depth) is not int or not 0 <= min_probe_depth <= TT_DEPTH_THRESHOLD_MAX:
        raise ValueError('invalid_tt_depth_threshold')
    if type(min_store_depth) is not int or not 0 <= min_store_depth <= TT_DEPTH_THRESHOLD_MAX:
        raise ValueError('invalid_tt_depth_threshold')
    if type(profile) is not bool:
        raise ValueError('invalid_tt_profile')
    return key_mode, replacement, ways, min_probe_depth, min_store_depth, profile


@dataclass
class TTDiagnostics:
    """一探索について、同じ局面の発見と値を再利用できた回数を記録する。"""

    capacity: int = 0
    probes: int = 0
    state_hits: int = 0
    depth_hits: int = 0
    depth_misses: int = 0
    exact: int = 0
    lower: int = 0
    upper: int = 0
    collisions: int = 0
    stores: int = 0
    replacements: int = 0
    peak_entries: int = 0
    best_move_stores: int = 0
    probe_skips: int = 0
    store_skips: int = 0
    move_lookups: int = 0
    move_hits: int = 0
    index_ns: int = 0
    probe_ns: int = 0
    store_ns: int = 0
    key_ns: int = 0
    init_ns: int = 0
    move_ns: int = 0


def _valid_tt_move(move: Move | None) -> bool:
    """TTに保持する最善手が座標tupleとして妥当かを検査する。"""
    return move is None or (
        type(move) is tuple
        and len(move) == 2
        and all(type(value) is int and 0 <= value < 8 for value in move)
    )


def _mix_tt_key(key: int) -> int:
    """大きな整数キーを64bitに畳み込み、添字の下位ビット偏りを減らす。

    SplitMix64と同じ混合関数を使い、等価性の判定には使わない。
    """
    # 単純なXORでは黒白の配置差が消えるため、白のbitを回転してから混ぜる。
    low = key & _TT_BOARD_MASK
    high = (key >> 64) & _TT_BOARD_MASK
    turn = key >> 128
    rotated = ((high << 17) | (high >> 47)) & _TT_BOARD_MASK
    value = (low ^ rotated ^ ((turn * 0x9E3779B97F4A7C15) & _TT_BOARD_MASK)) & _TT_BOARD_MASK
    value ^= value >> 30
    value = (value * 0xBF58476D1CE4E5B9) & _TT_BOARD_MASK
    value ^= value >> 27
    value = (value * 0x94D049BB133111EB) & _TT_BOARD_MASK
    value ^= value >> 31
    return value


def _encode_tt_move(move: Move | None) -> int:
    """最善手を0（なし）または1〜64の整数へ変換する。"""
    if move is None:
        return 0
    return 1 + (move[1] << 3) + move[0]


def _decode_tt_move(code: int) -> Move | None:
    """0〜64の整数を最善手の座標tupleへ戻す。"""
    if code == 0:
        return None
    value = code - 1
    return (value & 7, value >> 3)


class _LightEntry:
    """TT-2Bの軽量エントリ。スロット確保後は書き換えだけで再利用する。"""

    __slots__ = ('key', 'depth', 'value', 'bound', 'best_move', 'generation')

    def __init__(
        self,
        key: _TTKey,
        depth: int,
        value: float,
        bound: str,
        best_move: Move | None,
        generation: int,
    ) -> None:
        """エントリの初期値を保持する。"""
        self.key = key
        self.depth = depth
        self.value = value
        self.bound = bound
        self.best_move = best_move
        self.generation = generation


@dataclass(frozen=True)
class _TTEntry:
    """根視点の値を、照合用の状態・残り深さ・境界種別・最善手と保持する。"""

    key: _TTKey
    depth: int
    value: float
    bound: str
    best_move: Move | None = None
    generation: int = 0


class _TranspositionTable:
    """1回の根探索が所有する置換表。キー方式・置換方針・way数を設定できる。"""

    def __init__(
        self,
        capacity: int,
        stats: TTDiagnostics | None,
        *,
        key_mode: str = 'object',
        replacement: str = 'tt1',
        ways: int = 1,
        min_probe_depth: int = 0,
        min_store_depth: int = 0,
        profile: bool = False,
    ) -> None:
        """設定を検証し、必要なスロットまたは辞書を事前確保する。

        既定値はTT-1と同じobjectキー・直接配置・tt1置換であり、
        既存呼出しの結果と診断を変えない。dictは容量超過時に最古の
        キーをFIFOで退避する。"""
        if capacity and (capacity < ways or capacity % ways):
            raise ValueError('invalid_tt_ways')
        self._key_mode = key_mode
        self._replacement = replacement
        self._ways = ways
        self._capacity = capacity
        self.min_probe_depth = min_probe_depth
        self.min_store_depth = min_store_depth
        self._profile = profile
        self._generation = 0
        self._slots: list[_TTEntry | None] | None = (
            None if key_mode == 'dict' else [None] * capacity
        )
        self._dict: dict[_TTKey, _TTEntry] | None = {} if key_mode == 'dict' else None
        self._new_mode = key_mode in TT2B_KEY_MODES
        if self._new_mode and (replacement != 'always' or ways != 1):
            raise ValueError('tt2b_mode_requires_always_1way')
        # TT-2Bの各方式はway=1を前提に、キーと付随情報を別々の配列へ格納する。
        self._light_slots: list[_LightEntry | None] | None = (
            [None] * capacity if key_mode == 'light' else None
        )
        self._ik_keys: list[int] | None = None
        self._ik_depth: array[int] | None = None
        self._ik_value: array[float] | None = None
        self._ik_bound: array[int] | None = None
        self._ik_move: array[int] | None = None
        self._ik_gen: array[int] | None = None
        self._pb: array[int] | None = None
        self._pw: array[int] | None = None
        self._pt: array[int] | None = None
        self._pd: array[int] | None = None
        self._pv: array[float] | None = None
        self._pbound: array[int] | None = None
        self._pmove: array[int] | None = None
        self._pgen: array[int] | None = None
        self._cmeta: array[int] | None = None
        if key_mode in ('intkey', 'mixed'):
            self._ik_keys = [-1] * capacity
            self._ik_depth = array('i', [0]) * capacity
            self._ik_value = array('d', [0.0]) * capacity
            self._ik_bound = array('i', [0]) * capacity
            self._ik_move = array('i', [0]) * capacity
            self._ik_gen = array('i', [0]) * capacity
        if key_mode in ('parallel', 'compact'):
            self._pb = array('Q', [0]) * capacity
            self._pw = array('Q', [0]) * capacity
            self._pt = array('i', [-1]) * capacity
            self._pv = array('d', [0.0]) * capacity
            self._pgen = array('i', [0]) * capacity
        if key_mode == 'parallel':
            self._pd = array('i', [0]) * capacity
            self._pbound = array('i', [0]) * capacity
            self._pmove = array('i', [0]) * capacity
        if key_mode == 'compact':
            self._cmeta = array('i', [0]) * capacity
        buckets = capacity // ways if capacity else 0
        self._mask = buckets - 1 if buckets else 0
        self.stats = stats if stats is not None else TTDiagnostics()
        self.stats.capacity = capacity
        self._last_move_depth: int | None = None

    def index(self, key: _TTKey) -> int:
        """hashは添字にだけ使い、等価性は探索値を読む前に別途照合する。

        TT-2Bの整数キー方式は完全な盤面と手番を1個の整数に符号化する。
        mixed/parallel/compactは混合関数で添字を作り、intkeyは整数hashをそのまま使う。
        """
        if self._dict is not None:
            return 0
        started = time.perf_counter_ns() if self._profile else 0
        if self._key_mode in ('intkey', 'mixed', 'parallel', 'compact'):
            if type(key) is not int or key < 0:
                raise ValueError('invalid_tt2b_key')
            slot = (hash(key) if self._key_mode == 'intkey' else _mix_tt_key(key)) & self._mask
        else:
            slot = (hash(key) & self._mask) * self._ways
        if self._profile:
            self.stats.index_ns += time.perf_counter_ns() - started
        return slot

    def _find(self, index: int, key: _TTKey) -> _TTEntry | None:
        """同じ実体キーを持つエントリを辞書またはway内から返す。"""
        if self._dict is not None:
            return self._dict.get(key)
        slots = self._slots
        assert slots is not None
        for slot_index in range(index, index + self._ways):
            entry = slots[slot_index]
            if entry is not None and entry.key == key:
                return entry
        return None

    def _lookup_new(self, index: int, key: _TTKey) -> tuple[int, float, str] | None:
        """TT-2B方式のスロットから深さ・値・境界を返す。キー全体を照合する。"""
        if self._key_mode == 'light':
            slots = self._light_slots
            assert slots is not None
            entry = slots[index]
            if entry is None or entry.key != key:
                return None
            return entry.depth, entry.value, entry.bound
        if type(key) is not int:
            raise ValueError('invalid_tt2b_key')
        if self._key_mode in ('intkey', 'mixed'):
            keys = self._ik_keys
            assert keys is not None and self._ik_depth is not None
            assert self._ik_value is not None and self._ik_bound is not None
            if keys[index] != key:
                return None
            return (
                int(self._ik_depth[index]),
                float(self._ik_value[index]),
                _TT_BOUND_NAMES[int(self._ik_bound[index])],
            )
        black = key & _TT_BOARD_MASK
        white = (key >> 64) & _TT_BOARD_MASK
        turn = key >> _TT_SIDE_SHIFT
        pb, pw, pt = self._pb, self._pw, self._pt
        assert pb is not None and pw is not None and pt is not None
        if pt[index] < 0 or pb[index] != black or pw[index] != white or pt[index] != turn:
            return None
        value = self._pv
        assert value is not None
        if self._key_mode == 'parallel':
            depth_arr, bound_arr = self._pd, self._pbound
            assert depth_arr is not None and bound_arr is not None
            return (
                int(depth_arr[index]),
                float(value[index]),
                _TT_BOUND_NAMES[int(bound_arr[index])],
            )
        meta_arr = self._cmeta
        assert meta_arr is not None
        meta = int(meta_arr[index])
        return meta & 0xFF, float(value[index]), _TT_BOUND_NAMES[(meta >> 8) & 3]

    def _occupied_new(self, index: int) -> bool:
        """TT-2B方式のスロットに既存エントリがあるかを返す。"""
        if self._key_mode == 'light':
            slots = self._light_slots
            assert slots is not None
            return slots[index] is not None
        if self._key_mode in ('intkey', 'mixed'):
            keys = self._ik_keys
            assert keys is not None
            return keys[index] != -1
        turn_arr = self._pt
        assert turn_arr is not None
        return turn_arr[index] >= 0

    def _move_new(self, index: int, key: _TTKey) -> tuple[Move | None, int | None]:
        """TT-2B方式で同一キーの最善手と保存深度を返す。"""
        if self._key_mode == 'light':
            slots = self._light_slots
            assert slots is not None
            entry = slots[index]
            if entry is None or entry.key != key:
                return None, None
            return entry.best_move, entry.depth
        if type(key) is not int:
            raise ValueError('invalid_tt2b_key')
        if self._key_mode in ('intkey', 'mixed'):
            keys = self._ik_keys
            move_arr = self._ik_move
            depth_arr = self._ik_depth
            assert keys is not None and move_arr is not None and depth_arr is not None
            if keys[index] != key:
                return None, None
            return _decode_tt_move(int(move_arr[index])), int(depth_arr[index])
        black = key & _TT_BOARD_MASK
        white = (key >> 64) & _TT_BOARD_MASK
        turn = key >> _TT_SIDE_SHIFT
        pb, pw, pt = self._pb, self._pw, self._pt
        assert pb is not None and pw is not None and pt is not None
        if pt[index] < 0 or pb[index] != black or pw[index] != white or pt[index] != turn:
            return None, None
        if self._key_mode == 'parallel':
            move_arr_p = self._pmove
            depth_arr_p = self._pd
            assert move_arr_p is not None and depth_arr_p is not None
            return _decode_tt_move(int(move_arr_p[index])), int(depth_arr_p[index])
        meta_arr = self._cmeta
        assert meta_arr is not None
        meta = int(meta_arr[index])
        return _decode_tt_move(meta >> 10), meta & 0xFF

    def _move_with_depth(self, index: int, key: _TTKey) -> tuple[Move | None, int | None]:
        """方式に応じて同一キーの最善手と保存深度を取り出す。"""
        if self._new_mode:
            return self._move_new(index, key)
        entry = self._find(index, key)
        if entry is None:
            return None, None
        return entry.best_move, entry.depth

    def last_move_depth(self) -> int | None:
        """直前のmove_forで取得した最善手の保存深度を返す。見つからなければNone。"""
        return self._last_move_depth

    def probe(self, index: int, key: _TTKey, depth: int, alpha: float, beta: float) -> float | None:
        """完全一致かつ同じ残り深さの正確値または十分な境界だけを返す。

        キーはハッシュ値ではなく実体を照合する。境界値は現在の探索窓で
        安全に判定できる場合だけ返し、照会で窓を狭めない。
        """
        stats = self.stats
        stats.probes += 1
        if depth < self.min_probe_depth:
            stats.probe_skips += 1
            return None
        started = time.perf_counter_ns() if self._profile else 0
        if self._new_mode:
            cached = self._lookup_new(index, key)
            if cached is None:
                if self._occupied_new(index):
                    stats.collisions += 1
                if self._profile:
                    stats.probe_ns += time.perf_counter_ns() - started
                return None
            entry_depth, entry_value, entry_bound = cached
            stats.state_hits += 1
        else:
            entry = self._find(index, key)
            if entry is None:
                if self._dict is None and self._slots is not None:
                    if any(
                        self._slots[slot_index] is not None
                        for slot_index in range(index, index + self._ways)
                    ):
                        stats.collisions += 1
                if self._profile:
                    stats.probe_ns += time.perf_counter_ns() - started
                return None
            stats.state_hits += 1
            entry_depth, entry_value, entry_bound = entry.depth, entry.value, entry.bound
        if entry_depth != depth:
            stats.depth_misses += 1
            if self._profile:
                stats.probe_ns += time.perf_counter_ns() - started
            return None
        stats.depth_hits += 1
        if entry_bound == 'EXACT':
            stats.exact += 1
        elif entry_bound == 'LOWER' and entry_value >= beta:
            stats.lower += 1
        elif entry_bound == 'UPPER' and entry_value <= alpha:
            stats.upper += 1
        else:
            if self._profile:
                stats.probe_ns += time.perf_counter_ns() - started
            return None
        if self._profile:
            stats.probe_ns += time.perf_counter_ns() - started
        return entry_value

    def _same_key_replaceable(self, old: _TTEntry, new_entry: _TTEntry) -> bool:
        """同じ局面の既存値を残すか判定する。alwaysだけが常に置換する。"""
        if self._replacement == 'always':
            return True
        return not (
            old.depth > new_entry.depth
            or (
                old.depth == new_entry.depth and old.bound == 'EXACT' and new_entry.bound != 'EXACT'
            )
        )

    def _store_dict(self, key: _TTKey, new_entry: _TTEntry) -> bool:
        """辞書へ保存し、容量超過時は最古のキーを退避する。"""
        table = self._dict
        assert table is not None
        stats = self.stats
        old = table.get(key)
        if old is not None:
            if not self._same_key_replaceable(old, new_entry):
                stats.store_skips += 1
                return False
            table[key] = new_entry
            stats.replacements += 1
            return True
        if len(table) >= self._capacity:
            del table[next(iter(table))]
            stats.replacements += 1
        else:
            stats.peak_entries += 1
        table[key] = new_entry
        return True

    def _store_array(self, index: int, key: _TTKey, new_entry: _TTEntry) -> bool:
        """固定長スロットへ保存し、設定した置換方針で犠牲スロットを選ぶ。"""
        slots = self._slots
        assert slots is not None
        stats = self.stats
        matching_slot = -1
        empty_slot = -1
        for slot_index in range(index, index + self._ways):
            entry = slots[slot_index]
            if entry is None:
                if empty_slot < 0:
                    empty_slot = slot_index
            elif entry.key == key:
                matching_slot = slot_index
                break
        if matching_slot >= 0:
            old = slots[matching_slot]
            assert old is not None
            if not self._same_key_replaceable(old, new_entry):
                stats.store_skips += 1
                return False
            slots[matching_slot] = new_entry
            stats.replacements += 1
            return True
        if empty_slot >= 0:
            slots[empty_slot] = new_entry
            stats.peak_entries += 1
            return True
        victim_index = index
        victim = slots[victim_index]
        assert victim is not None
        for slot_index in range(index + 1, index + self._ways):
            entry = slots[slot_index]
            assert entry is not None
            if self._replacement in ('depth', 'depth_newest'):
                if (entry.depth, entry.generation) < (victim.depth, victim.generation):
                    victim_index, victim = slot_index, entry
            elif entry.generation < victim.generation:
                victim_index, victim = slot_index, entry
        if self._replacement == 'depth' and new_entry.depth < victim.depth:
            stats.store_skips += 1
            return False
        if (
            self._replacement == 'depth_newest'
            and new_entry.depth < victim.depth
            and self._generation - victim.generation < _TT_AGE_LIMIT
        ):
            stats.store_skips += 1
            return False
        slots[victim_index] = new_entry
        stats.replacements += 1
        return True

    def _store_new(
        self,
        index: int,
        key: _TTKey,
        depth: int,
        value: float,
        bound_code: int,
        move: Move | None,
        generation: int,
    ) -> None:
        """TT-2B方式のスロットを常に置換し、占有数か置換数を更新する。"""
        stats = self.stats
        if self._key_mode == 'light':
            slots = self._light_slots
            assert slots is not None
            entry = slots[index]
            if entry is None:
                slots[index] = _LightEntry(
                    key, depth, value, _TT_BOUND_NAMES[bound_code], move, generation
                )
                stats.peak_entries += 1
            else:
                entry.key = key
                entry.depth = depth
                entry.value = value
                entry.bound = _TT_BOUND_NAMES[bound_code]
                entry.best_move = move
                entry.generation = generation
                stats.replacements += 1
            return
        if type(key) is not int:
            raise ValueError('invalid_tt2b_key')
        move_code = _encode_tt_move(move)
        if self._key_mode in ('intkey', 'mixed'):
            keys, depth_arr, value_arr = self._ik_keys, self._ik_depth, self._ik_value
            bound_arr, move_arr, gen_arr = (
                self._ik_bound,
                self._ik_move,
                self._ik_gen,
            )
            assert (
                keys is not None
                and depth_arr is not None
                and value_arr is not None
                and bound_arr is not None
                and move_arr is not None
                and gen_arr is not None
            )
            if keys[index] == -1:
                stats.peak_entries += 1
            else:
                stats.replacements += 1
            keys[index] = key
            depth_arr[index] = depth
            value_arr[index] = value
            bound_arr[index] = bound_code
            move_arr[index] = move_code
            gen_arr[index] = generation
            return
        black = key & _TT_BOARD_MASK
        white = (key >> 64) & _TT_BOARD_MASK
        turn = key >> _TT_SIDE_SHIFT
        pb, pw, pt = self._pb, self._pw, self._pt
        value_arr_p, gen_arr_p = self._pv, self._pgen
        assert (
            pb is not None
            and pw is not None
            and pt is not None
            and value_arr_p is not None
            and gen_arr_p is not None
        )
        if pt[index] < 0:
            stats.peak_entries += 1
        else:
            stats.replacements += 1
        pb[index] = black
        pw[index] = white
        pt[index] = turn
        value_arr_p[index] = value
        gen_arr_p[index] = generation
        if self._key_mode == 'parallel':
            depth_arr_p, bound_arr_p, move_arr_p = self._pd, self._pbound, self._pmove
            assert depth_arr_p is not None and bound_arr_p is not None and move_arr_p is not None
            depth_arr_p[index] = depth
            bound_arr_p[index] = bound_code
            move_arr_p[index] = move_code
            return
        meta_arr = self._cmeta
        assert meta_arr is not None
        meta_arr[index] = depth | (bound_code << 8) | (move_code << 10)

    def store(
        self,
        index: int,
        key: _TTKey,
        depth: int,
        value: float,
        window: tuple[float, float] | None,
        move: Move | None = None,
    ) -> None:
        """確定した値を登録する。葉は正確値、内部は探索開始窓で境界を分類する。

        moveはこのノードで選択した合法手だけを渡す。時間切れで未確定の値は
        呼出元が登録しない。設定した置換方針が保存を拒否した場合は診断だけを
        更新し、storesを増やさない。"""
        if not _valid_tt_move(move):
            raise ValueError('invalid_tt_move')
        stats = self.stats
        if depth < self.min_store_depth:
            stats.store_skips += 1
            return
        started = time.perf_counter_ns() if self._profile else 0
        bound = 'EXACT'
        if window is not None:
            if value <= window[0]:
                bound = 'UPPER'
            elif value >= window[1]:
                bound = 'LOWER'
        self._generation += 1
        if self._new_mode:
            self._store_new(
                index, key, depth, value, _TT_BOUND_CODES[bound], move, self._generation
            )
            stats.stores += 1
            if move is not None:
                stats.best_move_stores += 1
            if self._profile:
                stats.store_ns += time.perf_counter_ns() - started
            return
        new_entry = _TTEntry(key, depth, value, bound, move, self._generation)
        stored = (
            self._store_dict(key, new_entry)
            if self._dict is not None
            else self._store_array(index, key, new_entry)
        )
        if stored:
            stats.stores += 1
            if move is not None:
                stats.best_move_stores += 1
        if self._profile:
            stats.store_ns += time.perf_counter_ns() - started

    def move_for(self, index: int, key: _TTKey, *, depth: int | None = None) -> Move | None:
        """同じ局面に保存された最善手を返す。

        depthを指定した場合は保存深度が一致する場合だけ返す。指定しない場合は
        既存契約どおり保存深度を問わず返し、取得した深度はlast_move_depthで参照できる。
        """
        started = time.perf_counter_ns() if self._profile else 0
        stats = self.stats
        stats.move_lookups += 1
        move, entry_depth = self._move_with_depth(index, key)
        if move is not None and not _valid_tt_move(move):
            move = None
        if depth is not None and entry_depth != depth:
            move = None
        if move is None:
            self._last_move_depth = None
        else:
            self._last_move_depth = entry_depth
            stats.move_hits += 1
        if self._profile:
            stats.move_ns += time.perf_counter_ns() - started
        return move


def _run_alpha_beta(
    rows: BoardRows,
    color: str,
    depth: int,
    legal_moves_for: LegalMovesFor,
    apply_move: ApplyMove,
    root_moves: LegalMoves,
    ordered: bool,
    leaf_evaluator: LeafEvaluator | None = None,
    tt_capacity: int = 0,
    tt_stats: TTDiagnostics | None = None,
) -> AlphaBetaResult:
    """root順を固定し、内部だけ並べ替えるfail-soft Alpha-Beta。"""
    nodes = leaves = passes = cutoffs = 0
    capacity = validate_tt_capacity(tt_capacity)
    table = _TranspositionTable(capacity, tt_stats) if capacity else None

    def _visit(
        snapshot: BoardRows,
        turn: str,
        remaining: int,
        alpha: float,
        beta: float,
        known_moves: LegalMoves | None = None,
    ) -> tuple[float, Move | None]:
        """同じplacement深度とroot視点で実際に訪問した呼出しを数える。"""
        nonlocal nodes, leaves, passes, cutoffs
        nodes += 1
        key = None
        index_slot = 0
        window = None
        if table is not None and known_moves is None:
            key = (snapshot, turn)
            index_slot = table.index(key)
            cached = table.probe(index_slot, key, remaining, alpha, beta)
            if cached is not None:
                return cached, None
            window = (alpha, beta)
        moves = legal_moves_for(snapshot, turn) if known_moves is None else known_moves
        other = 'W' if turn == 'B' else 'B'
        if remaining == 0 or (not moves and not legal_moves_for(snapshot, other)):
            leaves += 1
            value = (
                evaluate_position(snapshot, color, legal_moves_for)
                if leaf_evaluator is None
                else _evaluate_leaf(
                    snapshot, turn, color, moves, other, legal_moves_for, leaf_evaluator
                )
            )
            if table is not None and key is not None:
                table.store(index_slot, key, remaining, value, None)
            return value, None
        if not moves:
            passes += 1
            value, _ = _visit(snapshot, other, remaining, alpha, beta)
            if table is not None and key is not None:
                table.store(index_slot, key, remaining, value, window)
            return value, None
        # rootを並べ替えない。後続子のfail-low同値では先行の厳密最善手を保つ。
        if ordered and known_moves is None:
            sequence = sorted(
                moves,
                key=lambda m: (m not in _CORNERS, -POSITION_WEIGHTS[m[1]][m[0]], m[1], m[0]),
            )
        else:
            sequence = sorted(moves, key=lambda m: (m[1], m[0]))
        maximizing = turn == color
        best = float('-inf') if maximizing else float('inf')
        selected = None
        for index, move in enumerate(sequence):
            value, _ = _visit(apply_move(snapshot, turn, move), other, remaining - 1, alpha, beta)
            if (maximizing and value > best) or (not maximizing and value < best):
                best, selected = value, move
            if maximizing:
                alpha = max(alpha, best)
            else:
                beta = min(beta, best)
            if alpha >= beta and index + 1 < len(sequence):
                cutoffs += 1
                break
        if table is not None and key is not None:
            table.store(index_slot, key, remaining, best, window, selected)
        return best, selected

    value, move = _visit(rows, color, depth, float('-inf'), float('inf'), root_moves)
    return AlphaBetaResult(move, value, depth, nodes, leaves, passes, cutoffs)


def search_alpha_beta(
    rows: BoardRows,
    color: str,
    depth: int,
    legal_moves_for: LegalMovesFor,
    apply_move: ApplyMove,
    *,
    ordered: bool = True,
    leaf_evaluator: LeafEvaluator | None = None,
    tt_capacity: int = 0,
    tt_stats: TTDiagnostics | None = None,
) -> AlphaBetaResult:
    """深度0〜4で厳密なroot値と従来同点順の最善手を返す。

    パスはplacement深度を消費しない。orderedは内部だけの単純順序。
    入力・乱数・実Boardは変更せず、callback例外は伝播する。
    """
    _validate_search_depth(depth, 0)
    if type(ordered) is not bool:
        raise ValueError('invalid_search_order')
    validate_position(rows, color)
    return _run_alpha_beta(
        rows,
        color,
        depth,
        legal_moves_for,
        apply_move,
        legal_moves_for(rows, color),
        ordered,
        leaf_evaluator,
        tt_capacity,
        tt_stats,
    )


def make_alpha_beta_selector(
    legal_moves_for: LegalMovesFor,
    apply_move: ApplyMove,
    *,
    depth: int = DEFAULT_SEARCH_DEPTH,
) -> MoveSelector:
    """固定深度1〜4の決定的な内部順序付きselectorを作る。"""
    _validate_search_depth(depth, 1)

    def _select_alpha_beta(rows: BoardRows, color: str, legal_moves: LegalMoves) -> Move | None:
        """完全な候補集合から選択し、実盤面の確定は本体へ委ねる。"""
        if not legal_moves:
            return None
        validate_position(rows, color)
        return _run_alpha_beta(
            rows, color, depth, legal_moves_for, apply_move, legal_moves, True
        ).move

    return _select_alpha_beta
