"""Eval-3 研究用評価器の数値一致・差分更新・射影・混合・量子化の検証。"""

from __future__ import annotations

import math
from typing import Any

import pytest

from harness import referee
from reversi_player.bitboard import BitPosition
from reversi_player.eval_2_features import FeatureSpec
from reversi_player.eval_2_model import Eval2Model
from reversi_player.eval_2_patterns import compile_patterns
from reversi_player.eval_3_model import (
    ArrayEval2Model,
    EvaluatorComponent,
    FastEval2Model,
    HybridEvaluator,
    IncrementalPatternModel,
    QuantizedEval2Model,
    component_from_eval2,
    project_model,
    table_memory_bytes,
)

_PATTERNS = compile_patterns(
    (
        # 角3x3の一部。D4像に同じ列の連続セルが含まれ、垂直抽出の演算順と
        # ビット抽出の回帰を検出する。
        ('corner3', ((0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (2, 0))),
        ('row4', ((0, 0), (1, 0), (2, 0), (3, 0))),
        ('col4', ((0, 0), (0, 1), (0, 2), (0, 3))),
        ('diag4', ((0, 0), (1, 1), (2, 2), (3, 3))),
    )
)


def _game_boards() -> list[BitPosition]:
    """合法手を決定的に選んで終盤までの盤面列を作る。"""
    rows: tuple[str, ...] = referee.INITIAL_ROWS
    color = 'B'
    boards = [BitPosition.from_rows(rows)]
    for ply in range(30):
        moves = referee.legal_moves(rows, color)
        if not moves:
            other = 'W' if color == 'B' else 'B'
            if referee.legal_moves(rows, other):
                color = other
                moves = referee.legal_moves(rows, color)
            else:
                break
        rows = referee.apply_move(rows, color, moves[(ply * 5 + 2) % len(moves)])
        boards.append(BitPosition.from_rows(rows))
        color = 'W' if color == 'B' else 'B'
    return boards


def _special_boards() -> list[BitPosition]:
    """石数境界・左右非対称・空盤面近傍を含む固定盤面を返す。"""
    boards = [
        BitPosition(0, 0),
        BitPosition((1 << 27) | (1 << 36), (1 << 28) | (1 << 35)),
        BitPosition(
            ((1 << 27) | (1 << 28) | (1 << 35) | (1 << 36)) << 8,
            (1 << 18) | (1 << 19) | (1 << 20) | (1 << 21),
        ),
    ]
    # 行方向に偏った石と縦方向に偏った石を混在させ、D4像ごとの差を出す。
    black = white = 0
    for index in range(64):
        if index % 7 == 0:
            black |= 1 << index
        elif index % 5 == 0:
            white |= 1 << index
    boards.append(BitPosition(black, white))
    return boards


def _synthetic_model(anchors: tuple[int, ...], mode: Any, scale: int = 1024) -> Eval2Model:
    """テスト用に全パターンを含む非対称な重みのモデルを作る。"""
    spec = FeatureSpec(_PATTERNS, anchors, mode)
    weights = [((column * 37) % 401) - 200 for column in range(spec.width)]
    # 位相ごとに最大絶対値を変え、量子化のスケール差を検出できるようにする。
    for column in range(len(weights)):
        weights[column] += ((column // 97) % 5) * 3
    return Eval2Model(spec, weights, scale)


@pytest.mark.parametrize(
    ('anchors', 'mode'),
    [
        ((0,), 'step'),
        ((0, 64), 'step'),
        ((0, 32, 64), 'step'),
        ((0, 64), 'linear'),
        ((0, 32, 64), 'linear'),
    ],
)
def test_fast_and_array_variants_match_reference_exactly(
    anchors: tuple[int, ...], mode: Any
) -> None:
    base = _synthetic_model(anchors, mode)
    fast = FastEval2Model.from_model(base)
    fast_array = FastEval2Model.from_model(base, use_array=True)
    array = ArrayEval2Model.from_model(base)
    boards = [*_game_boards(), *_special_boards()]
    for board in boards:
        for turn in ('B', 'W'):
            expected = base.own_value(board, turn)
            assert fast.own_value(board, turn) == expected
            assert fast_array.own_value(board, turn) == expected
            assert array.own_value(board, turn) == expected
            assert fast.black_value(board, turn) == base.black_value(board, turn)
            assert fast(board, turn) == base(board, turn)
            assert fast.from_mask(board, turn, 0) == base.from_mask(board, turn, 0)
            assert fast.unrolled(board, turn, 0) == base.unrolled(board, turn, 0)
    assert fast.uses_array is False
    assert fast_array.uses_array is True
    assert table_memory_bytes(array) < table_memory_bytes(base)
    assert table_memory_bytes(fast_array) == table_memory_bytes(array)
    assert table_memory_bytes(fast) > table_memory_bytes(array)


def test_fast_model_vertical_ops_preserve_reference_values() -> None:
    # 垂直連続セルの抽出で括弧が抜けていた旧実装では、corner3 の D4 像が
    # 参照実装と異なる値を返していた。少なくとも複数石数の非対称盤面で一致を確認する。
    base = _synthetic_model((0, 32, 64), 'step')
    fast = FastEval2Model.from_model(base)
    boards = [*_special_boards(), *_game_boards()]
    seen = 0
    for board in boards:
        for turn in ('B', 'W'):
            if base.own_value(board, turn) != 0.0:
                seen += 1
            assert fast.own_value(board, turn) == base.own_value(board, turn)
    assert seen > 0


@pytest.mark.parametrize(
    ('anchors', 'mode'),
    [
        ((0, 64), 'step'),
        ((0, 32, 64), 'step'),
        ((0, 64), 'linear'),
        ((0, 32, 64), 'linear'),
    ],
)
def test_incremental_reset_and_update_match_reference_exactly(
    anchors: tuple[int, ...], mode: Any
) -> None:
    model = _synthetic_model(anchors, mode)
    incremental = IncrementalPatternModel(model)
    boards = [*_game_boards(), *_special_boards()]
    # reset 直後と差分更新後の両方で比較する。
    for board in boards:
        incremental.reset(board)
        for turn in ('B', 'W'):
            assert incremental.own_value(turn) == model.own_value(board, turn)
            assert incremental.black_value(turn) == model.black_value(board, turn)
            assert incremental.leaf_value(turn) == model(board, turn)
    previous = boards[0]
    incremental.reset(previous)
    assert incremental.update(previous) == 0
    for board in boards[1:]:
        updated = incremental.update(board)
        assert updated >= 0
        assert incremental.stones == (board.black | board.white).bit_count()
        for turn in ('B', 'W'):
            assert incremental.own_value(turn) == model.own_value(board, turn)
            assert incremental.black_value(turn) == model.black_value(board, turn)
            assert incremental.leaf_value(turn) == model(board, turn)
        previous = board


def test_incremental_update_only_recomputes_affected_variants() -> None:
    model = _synthetic_model((0, 32, 64), 'step')
    incremental = IncrementalPatternModel(model)
    board = BitPosition(0, 0)
    incremental.reset(board)
    board_with_move = BitPosition(1 << 27, 1 << 28)
    updated = incremental.update(board_with_move)
    assert 0 < updated < incremental.variant_count
    # 変化セルを含む D4 像だけが更新対象になる。
    assert incremental.update(board_with_move) == 0
    assert incremental.variant_count == sum(len(pattern.masks) for pattern in model.spec.patterns)


def test_incremental_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError, match='invalid_incremental_model'):
        IncrementalPatternModel(object())  # type: ignore[arg-type]
    model = _synthetic_model((0,), 'step')
    incremental = IncrementalPatternModel(model)
    with pytest.raises(ValueError, match='invalid_bitboard_position'):
        incremental.reset('not a board')  # type: ignore[arg-type]
    with pytest.raises(ValueError, match='invalid_turn'):
        incremental.own_value('X')
    with pytest.raises(ValueError, match='incremental_undo_empty'):
        incremental.undo()


@pytest.mark.parametrize('anchors', [(0,), (0, 32, 64)])
def test_incremental_lazy_update_matches_reference_exactly(
    anchors: tuple[int, ...],
) -> None:
    model = _synthetic_model(anchors, 'step')
    incremental = IncrementalPatternModel(model, lazy=True)
    boards = [*_game_boards(), *_special_boards()]
    incremental.reset(boards[0])
    for board in boards:
        incremental.update(board)
        for turn in ('B', 'W'):
            assert incremental.own_value(turn) == model.own_value(board, turn)
            assert incremental.black_value(turn) == model.black_value(board, turn)
            assert incremental.leaf_value(turn) == model(board, turn)
            # 2回目の評価は未反映集合が空でも同じ値を返す。
            assert incremental.own_value(turn) == model.own_value(board, turn)


def test_incremental_undo_restores_branch_state_exactly() -> None:
    model = _synthetic_model((0, 32, 64), 'step')
    boards = [*_game_boards(), *_special_boards()]
    parent, child_a, child_b, grandchild = (
        boards[0],
        boards[10],
        boards[20],
        boards[-1],
    )
    for lazy in (False, True):
        incremental = IncrementalPatternModel(model, lazy=lazy, keep_history=True)
        incremental.reset(parent)
        incremental.update(child_a)
        incremental.update(grandchild)
        assert incremental.history_depth == 2
        incremental.undo()
        assert incremental.black_value('B') == model.black_value(child_a, 'B')
        assert incremental.history_depth == 1
        incremental.undo()
        assert incremental.black_value('W') == model.black_value(parent, 'W')
        # 巻き戻した親から別の子へ進み、参照モデルと一致する。
        incremental.update(child_b)
        for turn in ('B', 'W'):
            assert incremental.black_value(turn) == model.black_value(child_b, turn)
        incremental.undo()
        incremental.update(parent)
        assert incremental.black_value('B') == model.black_value(parent, 'B')


def test_projection_keeps_selected_weights_and_values() -> None:
    model = _synthetic_model((0, 32, 64), 'step')
    projected = project_model(model, ('corner3', 'row4'))
    assert [pattern.name for pattern in projected.spec.patterns] == [
        'corner3',
        'row4',
    ]
    manual = Eval2Model(
        projected.spec,
        projected.weights,
        model.scale,
    )
    assert projected.weights == manual.weights
    for board in [*_game_boards(), *_special_boards()]:
        for turn in ('B', 'W'):
            assert projected.own_value(board, turn) == manual.own_value(board, turn)
    expected_weights: list[int] = []
    by_name = {
        pattern.name: (offset, pattern)
        for offset, pattern in zip(model.spec.offsets, model.spec.patterns, strict=True)
    }
    for phase in range(len(model.spec.anchors)):
        phase_base = phase * model.spec.phase_width
        for name in ('corner3', 'row4'):
            offset, pattern = by_name[name]
            start = phase_base + offset
            expected_weights.extend(model.weights[start : start + pattern.table_size])
    assert projected.weights == tuple(expected_weights)


def test_projection_rejects_invalid_pattern_names() -> None:
    model = _synthetic_model((0,), 'step')
    with pytest.raises(ValueError, match='invalid_pattern_projection'):
        project_model(model, ())
    with pytest.raises(ValueError, match='invalid_pattern_projection'):
        project_model(model, ('row4', 'row4'))
    with pytest.raises(ValueError, match='unknown_pattern_name'):
        project_model(model, ('missing',))


def _simple_component(value: float) -> EvaluatorComponent:
    """指定値を返す検証用成分を作る。"""

    def leaf(board: BitPosition, turn: str) -> float:
        return value

    def masked(board: BitPosition, turn: str, move_mask: int) -> float:
        return value

    def stone(board: BitPosition, turn: str) -> float:
        return value * 64.0

    return EvaluatorComponent(leaf, masked, stone)


def test_hybrid_bounds_choose_by_stone_count_and_clamp() -> None:
    low = _simple_component(-1.5)
    middle = _simple_component(0.25)
    high = _simple_component(1.5)
    hybrid = HybridEvaluator([low, middle, high], bounds=(20, 40))
    assert hybrid.bounds == (20, 40)
    assert hybrid.weights is None

    def board_with_stones(count: int) -> BitPosition:
        return BitPosition((1 << count) - 1, 0)

    assert hybrid(board_with_stones(4), 'B') == -1.0
    assert hybrid(board_with_stones(20), 'B') == -1.0
    assert hybrid(board_with_stones(21), 'B') == 0.25
    assert hybrid(board_with_stones(40), 'B') == 0.25
    assert hybrid(board_with_stones(41), 'B') == 1.0
    assert hybrid.from_mask(board_with_stones(41), 'B', 0x10) == 1.0
    assert hybrid.unrolled(board_with_stones(41), 'B', 0x10) == 1.0
    assert hybrid.black_value(board_with_stones(21), 'B') == pytest.approx(16.0)


def test_hybrid_weights_normalize_and_skip_zero_components() -> None:
    components = [
        _simple_component(0.6),
        _simple_component(-0.3),
        _simple_component(0.9),
    ]
    hybrid = HybridEvaluator(components, weights=(0.2, 0.4, 0.4))
    assert hybrid.bounds is None
    assert hybrid.weights == pytest.approx((0.2, 0.4, 0.4))
    board = BitPosition(1, 2)
    assert hybrid(board, 'W') == pytest.approx(0.2 * 0.6 + 0.4 * -0.3 + 0.4 * 0.9)
    assert hybrid.from_mask(board, 'W', 0) == pytest.approx(0.2 * 0.6 + 0.4 * -0.3 + 0.4 * 0.9)

    # ゼロ重み成分が呼ばれても結果に寄与しないことを、例外を出す成分で確認する。
    def explode(board: BitPosition, turn: str) -> float:
        raise AssertionError('zero weight component must not be called')

    def explode_masked(board: BitPosition, turn: str, move_mask: int) -> float:
        raise AssertionError('zero weight component must not be called')

    zero = EvaluatorComponent(explode, explode_masked, explode)
    value = HybridEvaluator([_simple_component(0.5), zero], weights=(1.0, 0.0))
    assert value(board, 'B') == pytest.approx(0.5)


@pytest.mark.parametrize(
    'kwargs',
    [
        {'bounds': (20, 40), 'weights': (1.0, 1.0, 1.0)},
        {'bounds': (40, 20)},
        {'bounds': (20,)},
        {'bounds': (20, 20)},
        {'bounds': (True, 40)},
        {'bounds': (-1, 40)},
        {'bounds': (20, 65)},
        {'weights': (1.0, 1.0)},
        {'weights': (1.0, -0.1, 0.2)},
        {'weights': (1.0, float('nan'), 0.2)},
        {'weights': (1.0, float('inf'), 0.2)},
        {'weights': (0.0, 0.0, 0.0)},
        {'weights': (True, 0.5, 0.5)},
        {},
    ],
)
def test_hybrid_rejects_invalid_configuration(kwargs: dict[str, Any]) -> None:
    components = [_simple_component(0.1) for _ in range(3)]
    with pytest.raises(ValueError):
        HybridEvaluator(components, **kwargs)
    with pytest.raises(ValueError):
        HybridEvaluator([], bounds=(20, 40))
    with pytest.raises(ValueError):
        HybridEvaluator([object()], bounds=(20, 40))  # type: ignore[list-item]


def test_hybrid_validates_inputs_and_evaluates_eval2_components() -> None:
    model = _synthetic_model((0, 64), 'step')
    component = component_from_eval2(model)
    hybrid = HybridEvaluator([component, component], weights=(1.0, 1.0))
    board = _game_boards()[-1]
    assert hybrid(board, 'B') == model(board, 'B')
    assert hybrid.from_mask(board, 'W', 0) == model.from_mask(board, 'W', 0)
    assert hybrid.black_value(board, 'W') == model.black_value(board, 'W')
    with pytest.raises(ValueError, match='invalid_bitboard_position'):
        hybrid('bad', 'B')  # type: ignore[arg-type]
    with pytest.raises(ValueError, match='invalid_turn'):
        hybrid(board, 'X')
    with pytest.raises(ValueError, match='invalid_move_mask'):
        hybrid.from_mask(board, 'B', True)
    with pytest.raises(ValueError, match='invalid_turn'):
        hybrid.black_value(board, None)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match='invalid_bitboard_position'):
        hybrid.black_value('bad', 'B')  # type: ignore[arg-type]


@pytest.mark.parametrize('bits', [8, 16])
def test_quantized_model_is_deterministic_and_bounded(bits: int) -> None:
    base = _synthetic_model((0, 32, 64), 'linear')
    first = QuantizedEval2Model.from_model(base, bits=bits)
    second = QuantizedEval2Model.from_model(base, bits=bits)
    assert first.quantization_bits == bits
    assert first.dequant_scales == second.dequant_scales
    assert first.storage_bytes < table_memory_bytes(base)
    assert table_memory_bytes(first) == first.storage_bytes
    variants = sum(len(pattern.masks) for pattern in base.spec.patterns)
    boards = [*_game_boards(), *_special_boards()]
    for board in boards:
        for turn in ('B', 'W'):
            value = first.own_value(board, turn)
            assert value == second.own_value(board, turn)
            assert math.isfinite(value)
            terms = base.spec.phase_weights((board.black | board.white).bit_count())
            bound = (
                variants
                * 0.5
                * sum(float(weight) * first.dequant_scales[phase] for phase, weight in terms)
            )
            assert abs(value - base.own_value(board, turn)) <= bound + 1e-9
            assert first.black_value(board, turn) == pytest.approx(value if turn == 'B' else -value)


def test_quantization_bits_validation_and_storage_order() -> None:
    base = _synthetic_model((0, 32, 64), 'step')
    q16 = QuantizedEval2Model.from_model(base, bits=16)
    q8 = QuantizedEval2Model.from_model(base, bits=8)
    array = ArrayEval2Model.from_model(base)
    assert q8.storage_bytes < q16.storage_bytes < array.storage_bytes
    with pytest.raises(ValueError, match='invalid_quantization_bits'):
        QuantizedEval2Model.from_model(base, bits=12)


def test_fast_array_and_quantized_reject_invalid_models() -> None:
    model = _synthetic_model((0,), 'step')
    assert FastEval2Model.from_model(model).spec is model.spec
    assert ArrayEval2Model.from_model(model).spec is model.spec
    with pytest.raises(ValueError, match='invalid_bitboard_position'):
        FastEval2Model.from_model(model).own_value('bad', 'B')  # type: ignore[arg-type]
    with pytest.raises(ValueError, match='invalid_turn'):
        ArrayEval2Model.from_model(model).black_value(BitPosition(0, 0), 'X')
    with pytest.raises(ValueError, match='invalid_bitboard_position'):
        QuantizedEval2Model.from_model(model).own_value(None, 'B')  # type: ignore[arg-type]
