from __future__ import annotations

import contextlib
import io
import os
import random as random
import time
from typing import TYPE_CHECKING

_CHILD_ENTRY_NS = time.perf_counter_ns()

if TYPE_CHECKING:
    from typing import Any, Literal, TypeGuard
    from reversi_player import ai_engine, search_trace, timed_search
elif __package__:
    from . import ai_engine, search_trace, timed_search
else:
    import ai_engine
    import search_trace
    import timed_search


def _is_move(value: object) -> TypeGuard[ai_engine.Move]:
    """selectorの戻り値が通常tupleと厳密なint座標かを判定する。"""
    if type(value) is not tuple or len(value) != 2:
        return False

    x, y = value
    return type(x) is int and type(y) is int


class Pos(object):
    """盤面上の座標を表す。x は列、y は行で、左上を (0, 0) とする。"""

    def __init__(self, x: int, y: int) -> None:
        """座標を初期化する。盤面内かどうかの判定は is_valid() で行う。"""
        self.x = x
        self.y = y

    def is_valid(self) -> bool:
        """座標が 8×8 の盤面内にあれば True を返す。"""
        return 0 <= self.x < 8 and 0 <= self.y < 8

    def add(self, p: Pos) -> Pos:
        """別の座標または方向 p を加えた新しい Pos を返す。自身は変更しない。"""
        return Pos(self.x + p.x, self.y + p.y)

    def __add__(self, p: Pos) -> Pos:
        """+ 演算子で座標を加算し、新しい Pos を返す。"""
        return Pos(self.x + p.x, self.y + p.y)

    def __eq__(self, p: Any) -> Any:
        """座標を直接比較する既存の動的境界。非bool結果・短絡・属性例外も保持する。"""
        return self.x == p.x and self.y == p.y

    def __str__(self) -> str:
        """GUIとの通信で使う「x y」形式の文字列を返す。"""
        return '{} {}'.format(self.x, self.y)


# 8方向の相対座標。盤面の走査や石を挟める方向の判定に共用する。
AROUND = [
    Pos(-1, -1), Pos(-1, 0), Pos(-1, 1),
    Pos(0, -1), Pos(0, 1),
    Pos(1, -1), Pos(1, 0), Pos(1, 1)]


class Board(object):
    """リバーシの盤面を保持し、着手判定・盤面更新・GUI応答を行う。

    cell は cell[y][x] の二次元リストで、'B' は黒、'W' は白、
    'E' は空きマスを表す。内部の着手判定は _ask() に集約し、
    result() は現在の盤面だけから対局状態と勝敗を返す。
    """

    def __init__(self, *, selector: ai_engine.MoveSelector | None = None) -> None:
        """初期盤面を作り、任意の着手選択器を保持する。

        selector省略時は固定深度2の内部順序付きAlpha-Betaを使う。盤面規則と実盤面更新は
        常にBoardが担当する。
        """
        self.cell: list[list[str]] = [['E' for _ in range(8)] for _ in range(8)]
        self.cell[3][4] = 'B'
        self.cell[4][3] = 'B'
        self.cell[3][3] = 'W'
        self.cell[4][4] = 'W'
        self._selector = (
            ai_engine.make_alpha_beta_selector(legal_moves_for, apply_move)
            if selector is None else selector
        )

    def ask(self, color: str, pos: Pos) -> None:
        """着手可能かを検査し、GUI向けに OK または NG を出力する。

        color は 'B'（黒）または 'W'（白）、pos は候補座標。
        盤面は変更しない。座標・色が不正、または合法手でない場合は NG。
        """
        # 引数確認
        if color != 'B' and color != 'W':
            print('NG', flush=True)
            return
        elif not pos.is_valid():
            print('NG', flush=True)
            return

        # 場所の確認
        if self._ask(color, pos):
            print('OK', flush=True)
        else:
            print('NG', flush=True)

    def play(self, color: str, pos: Pos) -> None:
        """指定した合法手を盤面に反映し、GUI向けに結果を出力する。

        color は 'B'（黒）または 'W'（白）、pos は着手座標。
        不正な入力または置けない場所なら盤面を変更せず NG を出力する。
        """
        # 引数確認
        if color != 'B' and color != 'W':
            print('NG', flush=True)
            return
        elif not pos.is_valid():
            print('NG', flush=True)
            return

        # 駒を置く
        if self._play(color, pos):
            print('OK', flush=True)
        else:
            print('NG', flush=True)

    def genmove(self, color: str) -> None:
        """指定色の合法手から選択器で1手を選び、着手結果を出力する。

        合法手がある場合は盤面を更新して座標を出力する。
        合法手がない場合は NG を出力し、盤面は変更しない。
        """
        # 引数確認
        if color != 'B' and color != 'W':
            print('NG', flush=True)
            return

        # 駒を置く
        pos = self._genmove(color)

        if pos is not None:
            print(pos, flush=True)
        else:
            print('NG', flush=True)

    def showboard(self) -> None:
        """現在の盤面を8行の文字列にして標準出力へ表示する。"""
        print(self, flush=True)

    def result(self) -> Literal['B', 'W', 'D', 'NG']:
        """現在の盤面から対局状態または勝敗を返す。

        どちらかに合法手があれば 'NG'、両色とも合法手がなければ
        石数に応じて 'B'、'W'、'D' を返す。盤面は変更しない。
        """
        if self._has_legal_move('B') or self._has_legal_move('W'):
            return 'NG'

        black_count = sum(row.count('B') for row in self.cell)
        white_count = sum(row.count('W') for row in self.cell)

        if black_count > white_count:
            return 'B'
        elif white_count > black_count:
            return 'W'
        else:
            return 'D'

    def _get_reverse_pos(self, color: str, pos: Pos, direction: Pos) -> Pos | None:
        """1方向を調べ、石を挟める場合は自色の終点座標を返す。

        pos から direction へ進み、最初に相手の石があり、その先に
        空きマスを挟まず自色の石が続く場合に、その自色の座標を返す。
        条件を満たさない場合は None。盤面や pos 自体は変更しない。
        呼び出し側で color と pos の妥当性を確認しておく。
        """
        opposite = 'B' if color == 'W' else 'W'
        current = pos + direction
        # 下のコードと同じ
        # current = pos.add(direction)

        if not current.is_valid():
            return None
        elif self.cell[current.y][current.x] != opposite:
            return None

        while True:
            current = current + direction

            if not current.is_valid():
                return None
            elif self.cell[current.y][current.x] == 'E':
                return None
            elif self.cell[current.y][current.x] == color:
                return current

    def _play(self, color: str, pos: Pos) -> bool:
        """合法性を確認して着手し、成功したかを返す。

        合法手なら _update() で盤面を更新して True、置けなければ
        盤面を変えず False を返す。color と pos は有効値であること。
        """
        # 置けることの確認
        if not self._ask(color, pos):
            return False

        # ひっくり返す
        self._update(color, pos)

        return True

    def _ask(self, color: str, pos: Pos) -> bool:
        """空きマスで、少なくとも1方向に相手の石を挟めるか判定する。

        True は合法手、False は着手不可を表す。盤面は変更しない。
        color は 'B' または 'W'、pos は盤面内であることが前提。
        """
        if self.cell[pos.y][pos.x] != 'E':
            return False

        for direction in AROUND:
            p = self._get_reverse_pos(color, pos, direction)

            if p is not None:
                return True

        return False

    def _has_legal_move(self, color: str) -> bool:
        """指定色に合法手が1つでもあるかを返す。

        全マスを調べ、合法手が見つかった時点で True を返す。
        color は 'B' または 'W' であることが前提。盤面は変更しない。
        """
        for y in range(8):
            for x in range(8):
                if self._ask(color, Pos(x, y)):
                    return True

        return False

    def _update(self, color: str, pos: Pos) -> None:
        """合法手 pos に石を置き、挟んだ相手の石を自色に変える。

        pos は事前に _ask() で合法と確認済みであること。
        各方向の終点石は既に自色なので、その手前の石だけを反転する。
        """
        # 石を置く
        self.cell[pos.y][pos.x] = color

        # ひっくり返す
        for direction in AROUND:
            target = self._get_reverse_pos(color, pos, direction)

            if target is None:
                continue

            current = pos + direction

            while current != target:
                self.cell[current.y][current.x] = color
                current += direction

    def _genmove(self, color: str) -> Pos | None:
        """合法手を選択器へ渡し、検証後に実盤面へ一度だけ適用する。

        合法手がない場合は選択器を呼ばずNoneを返す。不正な選択結果や
        適用失敗はRuntimeErrorとし、成功座標を応答しない。
        """
        candidates: list[Pos] = []

        for y in range(8):
            for x in range(8):
                pos = Pos(x, y)

                if self._ask(color, pos):
                    candidates.append(pos)

        if len(candidates) == 0:
            return None

        rows = tuple(''.join(row) for row in self.cell)
        legal_moves = tuple((pos.x, pos.y) for pos in candidates)
        selection: object = self._selector(rows, color, legal_moves)
        if (
            not _is_move(selection)
            or not 0 <= selection[0] < 8
            or not 0 <= selection[1] < 8
            or selection not in legal_moves
        ):
            raise RuntimeError('selector_result_invalid')

        pos = candidates[legal_moves.index(selection)]
        if self._play(color, pos) is not True:
            raise RuntimeError('selector_apply_failed')

        return pos

    def __str__(self) -> str:
        """盤面を1行8マス、改行区切りの文字列にして返す。"""
        return '\n'.join(''.join(r) for r in self.cell)


def _board_from_rows(rows: ai_engine.BoardRows, color: str) -> Board:
    """検証したsnapshotから、実盤面と行を共有しない作業用Boardを作る。"""
    ai_engine.validate_position(rows, color)
    # 既定factoryを呼ばず、コピー構築が再帰しないようselectorを明示する。
    board = Board(selector=ai_engine.select_positional_move)
    board.cell = [list(row) for row in rows]
    return board


def legal_moves_for(rows: ai_engine.BoardRows, color: str) -> ai_engine.LegalMoves:
    """独立コピーで合法手を(y,x)順に列挙する。入力違反はValueError。"""
    board = _board_from_rows(rows, color)
    return tuple(
        (x, y) for y in range(8) for x in range(8) if board._ask(color, Pos(x, y))
    )


def apply_move(
    rows: ai_engine.BoardRows, color: str, move: ai_engine.Move
) -> ai_engine.BoardRows:
    """合法な1着手をコピーへ反転込みで適用し、新snapshotを返す。

    座標は通常tupleの厳密なint2個で0〜7。bool・非合法手・入力違反は
    ValueErrorとし、実Board・元snapshot・乱数・stdoutは変更しない。
    """
    board = _board_from_rows(rows, color)
    if not _is_move(move) or not 0 <= move[0] < 8 or not 0 <= move[1] < 8:
        raise ValueError('invalid_move')
    if not board._play(color, Pos(*move)):
        raise ValueError('illegal_move')
    return tuple(''.join(row) for row in board.cell)


def _dispatch(board: Board, cmd: list[str]) -> bool:
    """既存コマンドを処理し、quitだけFalseを返す。"""
    if cmd[0] == 'quit':
        return False
    if cmd[0] == 'name':
        print('ranger', flush=True)
    elif len(cmd) == 4 and cmd[0] == 'ask':
        board.ask(cmd[1], Pos(int(cmd[2]), int(cmd[3])))
    elif len(cmd) == 4 and cmd[0] == 'play':
        board.play(cmd[1], Pos(int(cmd[2]), int(cmd[3])))
    elif len(cmd) == 2 and cmd[0] == 'genmove':
        board.genmove(cmd[1])
    elif cmd[0] == 'showboard':
        board.showboard()
    elif cmd == ['result']:
        print(board.result(), flush=True)
    return True


def _research_evaluator(model_path: str, digest: str) -> timed_search.BitboardEvaluator:
    """研究専用の絶対パスとハッシュからモデルを一度読む。"""
    from pathlib import Path

    if TYPE_CHECKING:
        from reversi_player import nn_evaluation
    elif __package__:
        from . import nn_evaluation
    else:
        import nn_evaluation

    path = Path(model_path)
    if not path.is_absolute():
        raise ValueError('phase11_model_requires_absolute_path')
    return nn_evaluation.load_evaluator(path, digest)


def _research_selector(
    controller: timed_search.TimedSelector, output_path: str, *, measure_iterations: bool = False,
) -> ai_engine.MoveSelector:
    """研究時の探索診断だけを専用ファイルに記録する。"""
    from dataclasses import asdict
    import json
    from pathlib import Path

    path = Path(output_path)
    if not path.is_absolute():
        raise ValueError('phase11_metrics_requires_absolute_path')
    with path.open('x', encoding='utf-8'):
        pass

    def select(
        rows: ai_engine.BoardRows, turn: str, legal: ai_engine.LegalMoves,
    ) -> ai_engine.Move | None:
        """既存探索を呼び、着手と内部作業量を独立経路に保存する。"""
        iterations: list[timed_search.Iteration] | None = [] if measure_iterations else None
        start = time.perf_counter_ns()
        move = controller.select(rows, turn, legal, iterations=iterations)
        end = time.perf_counter_ns()
        elapsed = end - start
        result = controller.result
        if result is None:
            raise RuntimeError('phase11_search_result_missing')
        record: dict[str, object] = {'turn': turn, 'search_elapsed_ns': elapsed, **asdict(result)}
        if iterations is not None:
            record.update(
                search_start_ns=start, search_end_ns=end,
                empty_count=sum(row.count('E') for row in rows),
                iterations=[asdict(step) for step in iterations],
            )
        with path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(record, allow_nan=False) + '\n')
        return move

    return select


def main() -> None:
    """既定では採用済みManual MTを使い、明示設定と計測経路は維持する。"""
    model_path = os.environ.get(search_trace.MODEL_ENV)
    depth_argument = os.environ.get(timed_search.SEARCH_DEPTH_ENV)
    if depth_argument is not None and os.environ.get('REVERSI_EVAL_CONFIG'):
        raise ValueError('search_depth_requires_one_configuration_source')
    max_depth = int(depth_argument) if depth_argument is not None else None
    depth_mode = os.environ.get(timed_search.RESEARCH_DEPTH_ENV)
    depth_metrics = os.environ.get('REVERSI_DEPTH_METRICS')
    if depth_mode is not None:
        if depth_argument is not None or os.environ.get('REVERSI_EVAL_CONFIG'):
            raise ValueError('research_depth_requires_one_configuration_source')
        if depth_mode not in ('6', '7', '8', 'time'):
            raise ValueError('invalid_research_depth')
    research_depth: int | str | None = depth_mode
    if depth_mode is not None and depth_mode != 'time':
        research_depth = int(depth_mode)
    tt_argument = os.environ.get(ai_engine.TT_CAPACITY_ENV)
    if tt_argument is not None and os.environ.get('REVERSI_EVAL_CONFIG'):
        raise ValueError('tt_requires_one_configuration_source')
    tt_capacity = ai_engine.validate_tt_capacity(int(tt_argument)) if tt_argument is not None else 0
    if model_path is not None and os.environ.get('REVERSI_EVAL_CONFIG'):
        raise ValueError('search_model_requires_one_configuration_source')
    move_ordering = os.environ.get(timed_search.MOVE_ORDERING_ENV)
    if move_ordering is not None and os.environ.get('REVERSI_EVAL_CONFIG'):
        raise ValueError('move_ordering_requires_one_configuration_source')
    board_backend = os.environ.get(timed_search.BOARD_BACKEND_ENV)
    if board_backend is not None and os.environ.get('REVERSI_EVAL_CONFIG'):
        raise ValueError('board_backend_requires_one_configuration_source')
    ntuple_backend = os.environ.get(search_trace.NTUPLE_BACKEND_ENV)
    if ntuple_backend is not None and os.environ.get('REVERSI_EVAL_CONFIG'):
        raise ValueError('ntuple_backend_requires_one_configuration_source')
    manual_evaluation = os.environ.get(search_trace.MANUAL_EVALUATION_ENV)
    if manual_evaluation is not None and (model_path is not None or os.environ.get('REVERSI_EVAL_CONFIG')):
        raise ValueError('manual_evaluation_requires_one_configuration_source')
    research_path = os.environ.get('REVERSI_PHASE11_MODEL')
    research_digest = os.environ.get('REVERSI_PHASE11_MODEL_SHA256')
    research_metrics = os.environ.get('REVERSI_PHASE11_METRICS')
    if depth_metrics is not None and (research_depth is None or research_metrics is not None):
        raise ValueError('depth_metrics_requires_research_depth')
    if (research_path is None) != (research_digest is None):
        raise ValueError('incomplete_phase11_model_setting')
    research_evaluator = None
    if research_path is not None and research_digest is not None:
        if (
            os.environ.get('REVERSI_EVAL_CONFIG') or model_path is not None
            or manual_evaluation is not None or ntuple_backend is not None
            or board_backend != 'bitboard' or tt_capacity != 0
            or move_ordering not in (None, 'static')
        ):
            raise ValueError('phase11_model_requires_standalone_bitboard_settings')
        research_evaluator = _research_evaluator(research_path, research_digest)
    if research_metrics is not None and research_evaluator is None:
        raise ValueError('phase11_metrics_requires_research_model')
    explicit_profile = any(
        os.environ.get(name) is not None
        for name in (
            'REVERSI_EVAL_CONFIG',
            search_trace.MODEL_ENV,
            timed_search.SEARCH_DEPTH_ENV,
            timed_search.RESEARCH_DEPTH_ENV,
            ai_engine.TT_CAPACITY_ENV,
            timed_search.MOVE_ORDERING_ENV,
            timed_search.BOARD_BACKEND_ENV,
            search_trace.NTUPLE_BACKEND_ENV,
            search_trace.MANUAL_EVALUATION_ENV,
            'REVERSI_PHASE11_MODEL',
            'REVERSI_PHASE11_MODEL_SHA256',
        )
    )
    if not explicit_profile:
        research_depth = 'time'
        move_ordering = 'adap-d3-ekh-m1'
        board_backend = 'bitboard'
        manual_evaluation = 'manual-mobility'
    trace = search_trace.load(_CHILD_ENTRY_NS, legal_moves_for, apply_move)
    model = search_trace.load_search_model(model_path) if model_path is not None else None
    # 明示設定のない通常起動はCandidate-Cの正式評価済み6.5秒探索に固定する。
    controller = (
        timed_search.TimedSelector(
            legal_moves_for, apply_move,
            timed_search.load_policy(max_depth=max_depth, research_depth=research_depth),
            limit_ns=(
                timed_search.MAX_TIME_BUDGET_NS
                if research_evaluator is not None or research_depth is not None else None
            ),
            leaf_evaluator=model.artifact.model.value if model is not None else None,
            tt_capacity=tt_capacity,
            move_ordering=move_ordering if move_ordering is not None else 'static',
            board_backend=board_backend if board_backend is not None else 'array',
            bitboard_evaluator=research_evaluator or search_trace.direct_evaluator(
                ntuple_backend if ntuple_backend is not None else 'rows',
                board_backend if board_backend is not None else 'array', model,
                manual=manual_evaluation if manual_evaluation is not None else 'manual-v1',
            ),
        )
        if trace is None and not os.environ.get('REVERSI_EVAL_CONFIG') else None
    )
    selector: ai_engine.MoveSelector | None = trace.select if trace is not None else (
        controller.select if controller is not None else None
    )
    if research_metrics is not None:
        assert controller is not None
        selector = _research_selector(controller, research_metrics)
    if depth_metrics is not None:
        assert controller is not None
        selector = _research_selector(controller, depth_metrics, measure_iterations=True)
    board = Board(selector=selector)
    if trace is not None:
        trace.ready()
    index = 0
    while True:
        try:
            line = input()
        except EOFError:
            # name単独の取得など、呼び出し元が入力を閉じた場合も正常終了する。
            return
        received = time.perf_counter_ns()
        if trace is not None:
            trace.begin(received)
        elif controller is not None:
            controller.begin(received)
        cmd = line.split()
        if trace is None:
            running = _dispatch(board, cmd)
        else:
            before = tuple(''.join(row) for row in board.cell)
            response = io.StringIO()
            with contextlib.redirect_stdout(response):
                running = _dispatch(board, cmd)
            trace.record(index, line.strip(), received, before, response.getvalue())
            print(response.getvalue(), end='', flush=True)
        if not running:
            return
        index += 1


if __name__ == '__main__':
    from pathlib import Path

    _here = Path(__file__).resolve()
    _repo_root = _here.parents[1] if len(_here.parents) > 1 else None
    _repo_layout = (
        _repo_root is not None
        and (_repo_root / 'pyproject.toml').is_file()
        and (_repo_root / 'reversi_player' / 'candidate_e.py').is_file()
    )
    if (
        not __package__ and not _repo_layout
        and _here.with_name('candidate_e.py').is_file()
    ):
        if TYPE_CHECKING:
            from reversi_player import candidate_e
        else:
            import candidate_e

        candidate_e.main()
    else:
        main()

