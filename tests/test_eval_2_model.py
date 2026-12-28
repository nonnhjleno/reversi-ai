"""研究用Eval-2パターン評価器の数値・形式・破損検査。"""

import hashlib
import json
from pathlib import Path

import pytest

from reversi_player.bitboard import BitPosition
from reversi_player.eval_2_features import FeatureSpec
from reversi_player.eval_2_model import Eval2Model, load_model
from reversi_player.eval_2_patterns import INITIAL_PATTERNS


def _game_boards():
    """初期盤面から決定的に合法対局を進め、途中の盤面を返す。"""
    from harness import referee

    rows = referee.INITIAL_ROWS
    color = 'B'
    result = [BitPosition.from_rows(rows)]
    for ply in range(24):
        moves = referee.legal_moves(rows, color)
        if not moves:
            other = 'W' if color == 'B' else 'B'
            if referee.legal_moves(rows, other):
                color = other
                moves = referee.legal_moves(rows, color)
            else:
                break
        rows = referee.apply_move(rows, color, moves[(ply * 7 + 3) % len(moves)])
        result.append(BitPosition.from_rows(rows))
        color = 'W' if color == 'B' else 'B'
    return result


@pytest.mark.parametrize(
    ('anchors', 'mode'),
    [((0,), 'step'), ((0, 64), 'step'), ((0, 32, 64), 'step'), ((0, 64), 'linear')],
)
def test_model_matches_sparse_feature_inner_product(anchors, mode):
    spec = FeatureSpec(INITIAL_PATTERNS, anchors, mode)
    weights = [((column * 37) % 401) - 200 for column in range(spec.width)]
    model = Eval2Model(spec, weights, 512)
    assert model.weights == tuple(weights)
    assert model.scale == 512
    for board in _game_boards():
        for turn in ('B', 'W'):
            expected = model.predict_row(spec.row(board, turn))
            assert model.own_value(board, turn) == pytest.approx(expected, abs=1e-12)
            assert model.black_value(board, turn) == pytest.approx(
                expected if turn == 'B' else -expected, abs=1e-12
            )


def test_black_leaf_value_clamps_to_derived_scale():
    spec = FeatureSpec(INITIAL_PATTERNS, (0,), 'step')
    board = _game_boards()[-1]
    huge = single_weight_spec_model(spec, (1 << 20) * 64 * 4)
    assert huge(board, 'B') == 1.0
    assert huge(board, 'W') == -1.0
    assert huge.from_mask(board, 'B', 0) == 1.0
    assert huge.unrolled(board, 'B', 0) == 1.0
    small = Eval2Model(spec, [0] * spec.width, 1024)
    assert small(board, 'B') == 0.0
    assert small(board, 'W') == 0.0


def test_line_table_matches_reference_conversion():
    """最適化した参照表が全入力で元の3進index変換と一致する。"""
    from reversi_player import eval_2_model

    cell_count, offsets = 4, (0, 1, 2, 3)
    key = (cell_count, offsets)
    eval_2_model._LINE_TABLE_CACHE.pop(key, None)
    table = eval_2_model._line_table(cell_count, offsets)
    assert len(table) == 65536
    powers = tuple(3 ** (cell_count - 1 - pos) for pos in range(cell_count))
    for own_byte in range(256):
        for other_byte in range(256):
            expected = 0
            for pos, bit_offset in enumerate(offsets):
                if (own_byte >> bit_offset) & 1:
                    expected += powers[pos]
                elif (other_byte >> bit_offset) & 1:
                    expected += 2 * powers[pos]
            assert table[own_byte | (other_byte << 8)] == expected


def single_weight_spec_model(spec, weight):
    """空盤面で参照される先頭列だけを非零にする。"""
    weights = [0] * spec.width
    weights[0] = weight
    return Eval2Model(spec, weights, 1024)


def test_own_view_is_invariant_under_d4_and_color_exchange():
    spec = FeatureSpec(INITIAL_PATTERNS, (0, 32, 64), 'linear')
    weights = [((column * 13) % 97) - 48 for column in range(spec.width)]
    model = Eval2Model(spec, weights, 256)
    board = _game_boards()[-1]
    own = model.own_value(board, 'B')
    swapped = BitPosition(board.white, board.black)
    assert model.own_value(swapped, 'W') == pytest.approx(own, abs=1e-12)

    # 盤面を左右反転・転置しても、D4像の和は変わらない。
    def flip_columns(mask):
        return sum(
            ((mask >> (8 * y + x)) & 1) << (8 * y + 7 - x) for y in range(8) for x in range(8)
        )

    reflected = BitPosition(flip_columns(board.black), flip_columns(board.white))
    assert model.own_value(reflected, 'B') == pytest.approx(own, abs=1e-12)


def test_roundtrip_and_checksum_validation(tmp_path: Path):
    spec = FeatureSpec(INITIAL_PATTERNS, (0, 40), 'step')
    weights = [((column * 29) % 1001) - 500 for column in range(spec.width)]
    model = Eval2Model(spec, weights, 1024)
    raw = model.to_dict()
    restored = Eval2Model.from_dict(json.loads(json.dumps(raw)))
    assert restored.to_dict() == raw
    assert restored.weights == model.weights
    assert restored.digest() == model.digest()
    path = tmp_path / 'model.json'
    encoded = json.dumps(raw, sort_keys=True, separators=(',', ':')).encode()
    path.write_bytes(encoded)
    checksum = hashlib.sha256(encoded).hexdigest()
    loaded = load_model(path, checksum)
    assert loaded.digest() == model.digest()
    with pytest.raises(ValueError, match='model_hash_mismatch'):
        load_model(path, '0' * 64)
    with pytest.raises(ValueError, match='model_hash_mismatch'):
        load_model(path, 'abc')


def test_corrupt_model_shapes_types_and_unknown_keys_are_rejected(tmp_path: Path):
    spec = FeatureSpec(INITIAL_PATTERNS, (0,), 'step')
    model = Eval2Model(spec, [0] * spec.width, 1024)
    raw = model.to_dict()
    bad_variants = []
    for key, value in (('mode', 'cubic'), ('scale', 0), ('scale', 2**21), ('width', 1)):
        altered = dict(raw)
        altered[key] = value
        bad_variants.append(altered)
    altered = dict(raw)
    altered['weights'] = [0] * (spec.width - 1)
    bad_variants.append(altered)
    altered = dict(raw)
    altered['weights'][0] = 1.0
    bad_variants.append(altered)
    altered = dict(raw)
    altered['weights'][0] = 2**31
    bad_variants.append(altered)
    altered = dict(raw)
    altered['unknown'] = 1
    bad_variants.append(altered)
    for altered in bad_variants:
        with pytest.raises(ValueError):
            Eval2Model.from_dict(altered)
        path = tmp_path / 'bad.json'
        path.write_text(json.dumps(altered))
        with pytest.raises(ValueError):
            load_model(path)
    path = tmp_path / 'unknown.json'
    path.write_text(json.dumps({'format': 'eval-2-pattern-model-v1'}))
    with pytest.raises(ValueError):
        load_model(path)


def test_duplicate_json_keys_and_nonfinite_values_are_rejected(tmp_path: Path):
    path = tmp_path / 'duplicate.json'
    path.write_text('{"format":"eval-2-pattern-model-v1","format":"x"}')
    with pytest.raises(ValueError):
        load_model(path)
    spec = FeatureSpec(INITIAL_PATTERNS, (0,), 'step')
    with pytest.raises(ValueError, match='invalid_model_scale'):
        Eval2Model(spec, [0] * spec.width, True)
    with pytest.raises(ValueError, match='invalid_model_weight'):
        Eval2Model(spec, [float('nan')] * spec.width, 1024)
    with pytest.raises(ValueError, match='invalid_model_width'):
        Eval2Model(spec, [], 1024)


def test_invalid_evaluation_inputs_are_rejected():
    spec = FeatureSpec(INITIAL_PATTERNS, (0,), 'step')
    model = Eval2Model(spec, [0] * spec.width, 1024)
    board = BitPosition(0, 0)
    with pytest.raises(ValueError):
        model.own_value(board, 'X')
    with pytest.raises(ValueError):
        Eval2Model(object(), [], 1)
    with pytest.raises(ValueError):
        Eval2Model(spec, [0] * spec.width, 1024).from_mask(board, 'B', 'x')
    with pytest.raises(ValueError):
        model.predict_row(((spec.width, 1.0),))
    with pytest.raises(ValueError):
        model.predict_row(((0, float('nan')),))


def test_fast_line_and_gather_paths_match_sparse_inner_product():
    from reversi_player.eval_2_patterns import compile_patterns

    rich = compile_patterns(
        (
            *((p.name, p.coordinates) for p in INITIAL_PATTERNS),
            ('line8_row2', tuple((x, 1) for x in range(8))),
            ('line8_row3', tuple((x, 2) for x in range(8))),
            ('diag6', tuple((x, x + 2) for x in range(6))),
            ('diag7', tuple((x, x + 1) for x in range(7))),
            ('corner2x5', tuple((x, y) for y in range(2) for x in range(5))),
        )
    )
    spec = FeatureSpec(rich, (16, 36, 52), 'linear')
    weights = [((column * 53) % 409) - 204 for column in range(spec.width)]
    model = Eval2Model(spec, weights, 1024)
    for board in _game_boards():
        for turn in ('B', 'W'):
            expected = model.predict_row(spec.row(board, turn))
            assert model.own_value(board, turn) == pytest.approx(expected, abs=1e-12)
            assert model.unrolled(board, turn, 0) == pytest.approx(
                max(-1.0, min(1.0, (expected if turn == 'B' else -expected) / 64.0)),
                abs=1e-12,
            )
