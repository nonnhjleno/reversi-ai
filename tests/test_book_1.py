"""Book-1のD4正規化・読込検証・探索順優先・fallback契約を検証する。"""

from __future__ import annotations

import gzip
import json
import time
from pathlib import Path

import pytest

from harness import referee
from reversi_player import bitboard, opening_book, timed_search
from tools import integration_2_runtime as runtime


def _board_after(moves: list[tuple[int, int]]) -> bitboard.BitPosition:
    board = bitboard.BitPosition.from_rows(referee.INITIAL_ROWS)
    turn = 'B'
    for move in moves:
        assert move in board.legal_moves(turn)
        board = board.play(turn, move)
        turn = 'W' if turn == 'B' else 'B'
    return board


def _entry_for(
    board: bitboard.BitPosition,
    turn: str,
    moves: list[tuple[int, int]],
    *,
    weights: list[int] | None = None,
) -> opening_book.BookEntry:
    canonical_black, canonical_white, transform = opening_book.canonical_board(
        board.black, board.white
    )
    weight_values = weights if weights is not None else [1] * len(moves)
    total = sum(weight_values)
    canonical_moves = [
        opening_book.BookMove(
            opening_book.transform_move(move, transform),
            weight,
            weight / total,
        )
        for move, weight in zip(moves, weight_values)
    ]
    canonical_moves.sort(key=lambda item: (-item.weight, item.move[1], item.move[0]))
    return opening_book.BookEntry(
        canonical_black,
        canonical_white,
        turn,
        tuple(canonical_moves),
        None,
        'test-frequencies',
        'unit-test',
    )


def _book(entries: list[opening_book.BookEntry]) -> opening_book.OpeningBook:
    return opening_book.OpeningBook(
        'test-book',
        {'source': 'unit-test'},
        {entry.key: entry for entry in entries},
        '0' * 64,
        False,
    )


def test_all_d4_transforms_are_roundtrip_and_canonical_invariant() -> None:
    """全8変換で盤面・着手座標が往復し、正規形は変換に依存しない。"""
    board = _board_after([(2, 3), (2, 2), (4, 5), (2, 4), (3, 2), (5, 6), (4, 6), (4, 2)])
    for transform in range(8):
        black = opening_book._transform_bits(board.black, transform)
        white = opening_book._transform_bits(board.white, transform)
        expected_black = 0
        expected_white = 0
        for y in range(8):
            for x in range(8):
                mapped = opening_book.transform_move((x, y), transform)
                bit = 1 << (8 * mapped[1] + mapped[0])
                if board.black & (1 << (8 * y + x)):
                    expected_black |= bit
                if board.white & (1 << (8 * y + x)):
                    expected_white |= bit
        assert black == expected_black
        assert white == expected_white
        transformed = bitboard.BitPosition(black, white)
        for move in board.legal_moves('W'):
            mapped = opening_book.transform_move(move, transform)
            assert opening_book.inverse_transform_move(mapped, transform) == move
            assert mapped in transformed.legal_moves('W')
        assert (
            opening_book.canonical_board(black, white)[:2]
            == (opening_book.canonical_board(board.black, board.white)[:2])
        )
    canonical = opening_book.canonical_board(board.black, board.white)[:2]
    for transform in range(8):
        black = opening_book._transform_bits(board.black, transform)
        white = opening_book._transform_bits(board.white, transform)
        assert opening_book.canonical_board(black, white)[:2] == canonical


def test_lookup_inverse_transforms_legal_moves_and_rejects_illegal() -> None:
    """Book候補を実盤面へ逆変換し、合法性と順位を維持する。"""
    board = _board_after([(2, 3), (2, 2), (4, 5), (2, 4), (3, 2), (5, 6), (4, 6), (4, 2)])
    legal = board.legal_moves('W')
    chosen = [legal[0], legal[2]]
    entry = _entry_for(board, 'W', chosen, weights=[3, 1])
    book = _book([entry])
    hit = book.lookup(board.to_rows(), 'W')
    assert hit is not None
    assert [item.move for item in hit.moves] == list(chosen)
    assert [item.weight for item in hit.moves] == [3, 1]
    assert hit.top is not None
    # 候補のない局面は未登録としてNoneを返す。
    other = _board_after([(2, 3), (2, 2), (4, 5), (2, 4), (3, 2), (5, 6), (4, 6)])
    assert book.lookup(other.to_rows(), 'W') is None


def test_lookup_symmetric_board_uses_returned_canonical_transform() -> None:
    """対称盤面では返した正規化変換の逆像が合法手として得られる。"""
    board = bitboard.BitPosition(0x00000000040E0400, 0x0000001C18100200)
    moves = (
        opening_book.BookMove((5, 3), 2, 2 / 3),
        opening_book.BookMove((2, 5), 1, 1 / 3),
    )
    entry = opening_book.BookEntry(
        board.black,
        board.white,
        'B',
        moves,
        None,
        'test-frequencies',
        'unit-test',
    )
    book = _book([entry])
    for transform in range(8):
        black, white = opening_book.transform_board(board.black, board.white, transform)
        transformed = bitboard.BitPosition(black, white)
        hit = book.lookup(transformed.to_rows(), 'B')
        _, _, canonical_transform = opening_book.canonical_board(black, white)
        assert hit is not None
        assert hit.key == entry.key
        assert hit.transform == canonical_transform
        expected = {
            opening_book.inverse_transform_move(item.move, canonical_transform)
            for item in entry.moves
        }
        assert {item.move for item in hit.moves} == expected
        assert expected <= set(transformed.legal_moves('B'))


def test_save_load_json_and_gzip_preserve_entries(tmp_path: Path) -> None:
    """JSONとgzipは同一内容を決定的に往復し、SHA-256照合できる。"""
    board = _board_after([(2, 3), (2, 2), (4, 5), (2, 4), (3, 2), (5, 6), (4, 6), (4, 2)])
    legal = board.legal_moves('W')
    entry = _entry_for(board, 'W', [legal[1], legal[0]], weights=[2, 1])
    book = _book([entry])
    raw = book.to_json_bytes()
    path = tmp_path / 'book.json'
    path.write_bytes(raw)
    loaded = opening_book.load_book_safe(path)
    assert loaded.fallback_reason is None and loaded.book is not None
    assert loaded.sha256 is not None
    assert loaded.book.entries == book.entries
    assert loaded.book.to_json_bytes() == raw
    gzip_path = tmp_path / 'book.json.gz'
    gzip_path.write_bytes(gzip.compress(raw))
    gzipped = opening_book.load_book_safe(gzip_path)
    assert gzipped.fallback_reason is None and gzipped.book is not None
    assert gzipped.book.entries == book.entries
    assert gzipped.book.compressed
    mismatch = opening_book.load_book_safe(path, expected_sha256='f' * 64)
    assert mismatch.book is None
    assert mismatch.fallback_reason == 'book_sha256_mismatch'


@pytest.mark.parametrize(
    ('mutator', 'reason_prefix'),
    [
        (lambda payload: payload.update(format_version=2), 'book_invalid:unsupported_book_format'),
        (lambda payload: payload.update(entry_count=2), 'book_invalid:book_entry_count_mismatch'),
        (
            lambda payload: payload['entries'][0]['moves'][0].update(weight=0),
            'book_invalid:invalid_book_move_weight',
        ),
        (
            lambda payload: payload['entries'][0]['moves'][0].update(move=[3, 3]),
            'book_invalid:illegal_or_duplicate_book_move',
        ),
        (
            lambda payload: payload['entries'].append(dict(payload['entries'][0])),
            'book_invalid:duplicate_book_entry',
        ),
    ],
)
def test_invalid_books_fall_back_without_exception(
    tmp_path: Path, mutator: object, reason_prefix: str
) -> None:
    """破損・不正Bookは例外を漏らさず読込失敗理由を返す。"""
    board = _board_after([(2, 3), (2, 2), (4, 5), (2, 4), (3, 2), (5, 6), (4, 6), (4, 2)])
    legal = board.legal_moves('W')
    payload = json.loads(_book([_entry_for(board, 'W', [legal[0]])]).to_json_bytes())
    assert callable(mutator)
    mutator(payload)
    path = tmp_path / 'bad.json'
    path.write_text(json.dumps(payload), encoding='utf-8')
    result = opening_book.load_book_safe(path)
    assert result.book is None
    assert result.fallback_reason is not None
    assert result.fallback_reason.startswith(reason_prefix)


def test_invalid_gzip_and_missing_file_fall_back_safely(tmp_path: Path) -> None:
    """壊れたgzipや不存在でも通常探索を止めない読込結果を返す。"""
    gzip_path = tmp_path / 'bad.gz'
    gzip_path.write_bytes(b'\x1f\x8bnot-gzip')
    result = opening_book.load_book_safe(gzip_path)
    assert result.book is None
    assert result.fallback_reason == 'book_invalid:invalid_gzip_book'
    missing = opening_book.load_book_safe(tmp_path / 'missing.json')
    assert missing.book is None
    assert missing.fallback_reason == 'book_read_error'


def test_root_preferred_moves_change_root_order_not_choice() -> None:
    """Book候補は根の探索順だけを変え、固定深度の選択と値を変えない。"""
    moves = [(2, 3), (2, 2), (4, 5), (2, 4), (3, 2), (5, 6), (4, 6), (4, 2)]
    rows = _board_after(moves).to_rows()
    legal = tuple(referee.legal_moves(rows, 'W'))
    policy = timed_search.ResponsePolicy(max_depth=3, target_ns=9_500_000_000)
    base_iterations: list[timed_search.Iteration] = []
    base_trace: list[timed_search.RootActionIteration] = []
    started = time.perf_counter_ns()
    base = timed_search.search_iterative(
        rows,
        'W',
        legal,
        lambda rows_, turn: tuple(referee.legal_moves(rows_, turn)),
        referee.apply_move,
        command_received_ns=started,
        policy=policy,
        move_ordering='adap-tt-rootpv-d3-ekh-m1',
        board_backend='bitboard',
        bitboard_evaluator=lambda _board, _turn: 0.0,
        iterations=base_iterations,
        root_action_trace=base_trace,
    )
    assert base_trace
    preferred = tuple(move for move in legal if move != base_trace[0].move)[:2]
    pref_iterations: list[timed_search.Iteration] = []
    pref_trace: list[timed_search.RootActionIteration] = []
    started = time.perf_counter_ns()
    pref = timed_search.search_iterative(
        rows,
        'W',
        legal,
        lambda rows_, turn: tuple(referee.legal_moves(rows_, turn)),
        referee.apply_move,
        command_received_ns=started,
        policy=policy,
        move_ordering='adap-tt-rootpv-d3-ekh-m1',
        board_backend='bitboard',
        bitboard_evaluator=lambda _board, _turn: 0.0,
        iterations=pref_iterations,
        root_action_trace=pref_trace,
        root_preferred_moves=preferred,
    )
    assert pref.move == base.move
    assert pref.value == base.value
    assert pref.completed_depth == base.completed_depth
    assert base_trace[0].move != preferred[0]
    assert pref_trace[0].move == preferred[0]
    # 既定候補のない通常探索と空候補は完全に同じ結果を返す。
    assert (
        timed_search.search_iterative(
            rows,
            'W',
            legal,
            lambda rows_, turn: tuple(referee.legal_moves(rows_, turn)),
            referee.apply_move,
            command_received_ns=time.perf_counter_ns(),
            policy=policy,
            move_ordering='adap-tt-rootpv-d3-ekh-m1',
            board_backend='bitboard',
            bitboard_evaluator=lambda _board, _turn: 0.0,
        ).move
        == base.move
    )


def test_runtime_passes_root_preferred_only_to_normal_search() -> None:
    """Integration-2実行部品はBook候補を通常探索の根順へ渡す。"""
    rows = referee.INITIAL_ROWS
    preferred = ((2, 3),)
    captured: dict[str, object] = {}

    def fake_search(
        rows_: object,
        color: str,
        moves: object,
        legal: object,
        apply: object,
        **kwargs: object,
    ) -> timed_search.TimedResult:
        del rows_, color, moves, legal, apply
        captured.update(kwargs)
        return timed_search.TimedResult(
            (2, 3),
            0.0,
            1,
            1,
            1,
            1,
            0,
            0,
            'max_depth_completed',
            1,
            None,
        )

    from tools import eval_3_common as common

    bundle = common.ModelBundle(verify_assets=False)
    evaluator = bundle.evaluator('eval1b_l4_fast')
    runtime.search_position(
        rows,
        'B',
        ((2, 3),),
        evaluator,
        controller=None,
        policy=common.d4_policy(),
        limit_ns=None,
        tt=common.TT_OFF,
        tt_stats=None,
        move_ordering='adap-tt-rootpv-d3-ekh-m1',
        search_fn=fake_search,
        root_preferred_moves=preferred,
    )
    assert captured['root_preferred_moves'] == preferred


def _player_config(
    tmp_path: Path,
    *,
    mode: str,
    book_path: Path | None,
    sha256: str | None = None,
) -> tuple[Path, Path]:
    config: dict[str, object] = {
        'candidate': 'eval1b_l4_fast',
        'time_mode': '6.5s',
        'ordering': 'adap-tt-rootpv-d3-ekh-m1',
        'tt': {
            'name': 'tt_s4',
            'capacity': 262144,
            'key_mode': 'packed',
            'replacement': 'always',
            'ways': 1,
            'min_probe_depth': 2,
            'min_store_depth': 2,
            'move_ordering': True,
            'value_reuse': True,
            'iteration_reuse': True,
        },
        'book': {'mode': mode},
    }
    if book_path is not None:
        book_spec: dict[str, object] = {'mode': mode, 'path': str(book_path)}
        if sha256 is not None:
            book_spec['sha256'] = sha256
        config['book'] = book_spec
    path = tmp_path / f'config_{mode}.json'
    path.write_text(json.dumps(config), encoding='utf-8')
    return path, tmp_path / f'steps_{mode}.jsonl'


def _patch_player_runner(
    monkeypatch: pytest.MonkeyPatch,
    rows: tuple[str, ...],
    color: str,
    legal: tuple[tuple[int, int], ...],
    fake_search_calls: list[dict[str, object]],
) -> None:
    """モデル読込とプロトコル入力を差し替え、探索呼出しだけを観測する。"""
    from tools import book_1_player

    class FakeEvaluator:
        candidate_id = 'eval1b_l4_fast'
        leaf = staticmethod(lambda _board, _turn: 0.0)
        masked = staticmethod(lambda _board, _turn, _mask: 0.0)

    def fake_search(*args: object, **kwargs: object) -> timed_search.TimedResult:
        fake_search_calls.append({'args': args, 'kwargs': kwargs})
        return timed_search.TimedResult(
            legal[0], 0.0, 4, 4, 1, 1, 0, 0, 'max_depth_completed', 0, None
        )

    def fake_main() -> None:
        timed_search.search_iterative(
            rows,
            color,
            legal,
            lambda rows_, turn: tuple(referee.legal_moves(rows_, turn)),
            referee.apply_move,
            command_received_ns=0,
            policy=timed_search.ResponsePolicy(max_depth=4, target_ns=9_000_000_000),
        )

    monkeypatch.setattr(timed_search, 'search_iterative', fake_search)
    monkeypatch.setattr(book_1_player.reversi, 'main', fake_main)
    monkeypatch.setattr(book_1_player.common, 'ModelBundle', lambda **_kwargs: object())
    monkeypatch.setattr(
        book_1_player.runtime,
        'build_candidate',
        lambda _bundle, _candidate: (FakeEvaluator(), None),
    )


def _book_entry_for_turn() -> tuple[bitboard.BitPosition, tuple[tuple[int, int], ...]]:
    board = _board_after([(2, 3), (2, 2), (4, 5), (2, 4), (3, 2), (5, 6), (4, 6), (4, 2)])
    legal = board.legal_moves('B')
    return board, tuple(legal)


def test_book_player_select_returns_top_candidate_without_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """selectはBook最上位手を探索なしで返し、stepログへ記録する。"""
    from tools import book_1_player

    board, legal = _book_entry_for_turn()
    entry = _entry_for(board, 'B', [legal[1], legal[0]], weights=[3, 1])
    book_path = tmp_path / 'book.json'
    book_path.write_bytes(_book([entry]).to_json_bytes())
    config_path, step_path = _player_config(tmp_path, mode='select', book_path=book_path)
    calls: list[dict[str, object]] = []
    _patch_player_runner(monkeypatch, board.to_rows(), 'B', legal, calls)
    monkeypatch.setenv('EVAL3_STEP_LOG', str(step_path))
    monkeypatch.setenv('EVAL3_PEAK_PATH', str(tmp_path / 'peak.json'))
    book_1_player.run_player(config_path)
    assert calls == []
    records = [json.loads(line) for line in step_path.read_text(encoding='utf-8').splitlines()]
    assert len(records) == 1
    assert records[0]['book_mode'] == 'select'
    assert records[0]['book_selected'] is True
    assert records[0]['stop_reason'] == 'book_select'
    assert records[0]['book_moves'] == [[legal[1][0], legal[1][1]], [legal[0][0], legal[0][1]]]


def test_book_player_order_passes_root_preferences_to_normal_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """orderは探索順だけへBook候補を渡し、通常探索の結果を記録する。"""
    from tools import book_1_player

    board, legal = _book_entry_for_turn()
    entry = _entry_for(board, 'B', [legal[-1], legal[0]], weights=[3, 1])
    book_path = tmp_path / 'book.json'
    book_path.write_bytes(_book([entry]).to_json_bytes())
    config_path, step_path = _player_config(tmp_path, mode='order', book_path=book_path)
    calls: list[dict[str, object]] = []
    _patch_player_runner(monkeypatch, board.to_rows(), 'B', legal, calls)
    monkeypatch.setenv('EVAL3_STEP_LOG', str(step_path))
    book_1_player.run_player(config_path)
    assert len(calls) == 1
    assert calls[0]['kwargs']['root_preferred_moves'] == (legal[-1], legal[0])
    record = json.loads(step_path.read_text(encoding='utf-8').splitlines()[0])
    assert record['book_mode'] == 'order'
    assert record['book_hit'] is True
    assert record['book_selected'] is False
    assert record['book_fallback_reason'] is None


def test_book_player_missing_book_falls_back_to_normal_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Book読込失敗時は通常探索へ戻り、stepログにfallback理由を残す。"""
    from tools import book_1_player

    board, legal = _book_entry_for_turn()
    config_path, step_path = _player_config(
        tmp_path, mode='select', book_path=tmp_path / 'missing.json'
    )
    calls: list[dict[str, object]] = []
    _patch_player_runner(monkeypatch, board.to_rows(), 'B', legal, calls)
    monkeypatch.setenv('EVAL3_STEP_LOG', str(step_path))
    book_1_player.run_player(config_path)
    assert len(calls) == 1
    assert calls[0]['kwargs']['root_preferred_moves'] == ()
    record = json.loads(step_path.read_text(encoding='utf-8').splitlines()[0])
    assert record['book_mode'] == 'select'
    assert record['book_hit'] is False
    assert record['book_selected'] is False
    assert record['book_fallback_reason'] == 'book_read_error'


def test_book_player_unregistered_position_uses_normal_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """登録のない局面では探索を省略せず、not_in_bookを記録する。"""
    from tools import book_1_player

    board, legal = _book_entry_for_turn()
    book_path = tmp_path / 'empty.json'
    book_path.write_bytes(_book([]).to_json_bytes())
    config_path, step_path = _player_config(tmp_path, mode='select', book_path=book_path)
    calls: list[dict[str, object]] = []
    _patch_player_runner(monkeypatch, board.to_rows(), 'B', legal, calls)
    monkeypatch.setenv('EVAL3_STEP_LOG', str(step_path))
    book_1_player.run_player(config_path)
    assert len(calls) == 1
    record = json.loads(step_path.read_text(encoding='utf-8').splitlines()[0])
    assert record['book_hit'] is False
    assert record['book_selected'] is False
    assert record['book_fallback_reason'] == 'not_in_book'


def test_book_player_rejects_unknown_mode_and_requires_path(tmp_path: Path) -> None:
    """設定の不正モードや経路欠落は起動前に拒否する。"""
    from tools import book_1_player

    with pytest.raises(ValueError, match='unknown_book_mode'):
        book_1_player._read_book_config({'book': {'mode': 'turbo'}})
    with pytest.raises(ValueError, match='book_path_required'):
        book_1_player._read_book_config({'book': {'mode': 'order'}})
    assert book_1_player._read_book_config({}) == ('off', None, None)


def test_select_result_satisfies_timed_result_contract() -> None:
    """即決結果は既定の期限と完了深度0を設定する。"""
    from tools import book_1_player

    policy = timed_search.ResponsePolicy(max_depth=6, target_ns=7_000_000_000)
    result = book_1_player._select_result((3, 4), started_ns=100, policy=policy)
    assert result.move == (3, 4)
    assert result.value is None
    assert result.completed_depth == 0
    assert result.stop_reason == 'book_select'
    assert result.stop_deadline_ns == 100 + 7_000_000_000 - 500_000_000
