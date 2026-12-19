"""実戦棋譜の局面抽出・参照探索・敗因仮説・回帰ベンチマークを扱う。

評価値は探索条件付きの推定値であり、有限深度参照を真の最善手として扱わない。
完全読みできる終盤では独立oracleと照合し、照合済みの値だけを確定値として記録する。
敗因カテゴリは候補であり、単一の観測や単一の探索結果から因果を断定しない。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import statistics
from typing import cast

from harness import openings, referee
from reversi_player import ai_engine, bitboard
from tools import game_analysis_store as store
from tools import game_analysis_sgf as sgf
from tools import search_quality as sq
from tools.phase11_data import canonical

CORNERS = frozenset({(0, 0), (0, 7), (7, 0), (7, 7)})
MOBILITY_JUMP_THRESHOLD = 4
MOBILITY_DROP_THRESHOLD = 4
FRONTIER_CHANGE_THRESHOLD = 4
ENDGAME_EMPTIES = 16
REGRET_BLUNDER_THRESHOLD = 0.05
EVAL_SWING_THRESHOLD = 0.10
SOURCE_FILES = (
    'tools/game_analysis.py',
    'tools/game_analysis_store.py',
    'tools/game_analysis_sgf.py',
    'tools/game_analysis_analysis.py',
    'tools/game_analysis_compare.py',
    'tools/search_quality.py',
    'harness/referee.py',
    'harness/openings.py',
    'reversi_player/bitboard.py',
    'reversi_player/ai_engine.py',
    'reversi_player/manual_evaluation.py',
    'reversi_player/timed_search.py',
)
ROOT = Path(__file__).resolve().parents[1]


def now_utc() -> str:
    """UTC形式の作成時刻を返す。"""
    return datetime.now(timezone.utc).isoformat()


def source_sha256() -> dict[str, str]:
    """比較条件を固定する対象ソースの改行統一SHA-256を返す。"""
    hashes: dict[str, str] = {}
    for name in SOURCE_FILES:
        path = ROOT / name
        if path.is_file():
            hashes[name] = hashlib.sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest()
    return hashes


def _other(color: str) -> str:
    """B/Wを反転する。"""
    return 'W' if color == 'B' else 'B'


def position_identity(board: Sequence[str], turn: str) -> dict[str, str]:
    """盤面と手番から安定した局面ID・完全hash・D4対称キーを返す。"""
    rows = tuple(board)
    exact_payload = store.canonical_json({'board': list(rows), 'turn': turn}).encode('utf-8')
    position_hash = hashlib.sha256(exact_payload).hexdigest()
    bit = bitboard.BitPosition.from_rows(rows)
    own, opponent = (bit.black, bit.white) if turn == 'B' else (bit.white, bit.black)
    first, second = canonical(own, opponent)
    return {
        'position_hash': position_hash,
        'position_id': 'pos-' + position_hash[:16],
        'symmetry_key': f'{first:016x}:{second:016x}',
        'orbit_id': openings.orbit_id(rows, turn),
    }


def _frontier(rows: Sequence[str], color: str) -> int:
    """指定色の石のうち、8近傍に空きマスがある石の数を返す。"""
    count = 0
    for y in range(8):
        for x in range(8):
            if rows[y][x] != color:
                continue
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    if dx == 0 and dy == 0:
                        continue
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < 8 and 0 <= ny < 8 and rows[ny][nx] == 'E':
                        count += 1
                        break
                else:
                    continue
                break
    return count


def _corner_count(rows: Sequence[str], color: str) -> int:
    """指定色が占有する角の数を返す。"""
    return sum(rows[y][x] == color for x, y in CORNERS)


def _features_before_after(
    pre: sgf.ReplayPosition, played: Mapping[str, object], post: sgf.ReplayPosition
) -> tuple[dict[str, object], list[str]]:
    """1着手前後の局面特徴量と候補抽出理由を返す。"""
    board = pre.board
    turn = pre.turn
    other = _other(turn)
    legal_before = referee.legal_moves(board, turn)
    opp_legal_before = referee.legal_moves(board, other)
    opp_legal_after = referee.legal_moves(post.board, other)
    own_legal_after = referee.legal_moves(post.board, turn)
    own_frontier_before = _frontier(board, turn)
    own_frontier_after = _frontier(post.board, turn)
    opp_frontier_before = _frontier(board, other)
    opp_frontier_after = _frontier(post.board, other)
    own_corners_before = _corner_count(board, turn)
    opp_corners_before = _corner_count(board, other)
    own_corners_after = _corner_count(post.board, turn)
    opp_corners_after = _corner_count(post.board, other)
    frontier_delta = own_frontier_after - own_frontier_before
    opp_mobility_jump = len(opp_legal_after) - len(opp_legal_before)
    own_mobility_drop = len(legal_before) - len(own_legal_after)
    move = played.get('move')
    point: tuple[int, int] | None = None
    if isinstance(move, list) and len(move) == 2:
        point = (cast(int, move[0]), cast(int, move[1]))
    reasons: list[str] = []
    if pre.last_move in CORNERS and pre.last_color == other:
        reasons.append('opponent_took_corner')
    if point in CORNERS:
        reasons.append('corner_taken')
    if opp_corners_after > opp_corners_before:
        reasons.append('opponent_corner_gained')
    if not legal_before:
        reasons.append('forced_pass_now')
    if not opp_legal_after and own_legal_after:
        reasons.append('opponent_forced_pass')
    if opp_mobility_jump >= MOBILITY_JUMP_THRESHOLD:
        reasons.append('opponent_mobility_jump')
    if own_mobility_drop >= MOBILITY_DROP_THRESHOLD or (
        len(own_legal_after) == 0 and len(legal_before) > 0
    ):
        reasons.append('own_mobility_drop')
    if abs(frontier_delta) >= FRONTIER_CHANGE_THRESHOLD:
        reasons.append('frontier_change_large')
    empties = sum(row.count('E') for row in board)
    if empties <= ENDGAME_EMPTIES:
        reasons.append('endgame_position')
    features: dict[str, object] = {
        'empties': empties,
        'own_legal_count': len(legal_before),
        'opponent_legal_before': len(opp_legal_before),
        'opponent_legal_after': len(opp_legal_after),
        'own_legal_after': len(own_legal_after),
        'opponent_mobility_jump': opp_mobility_jump,
        'own_mobility_drop': own_mobility_drop,
        'own_corners_before': own_corners_before,
        'opponent_corners_before': opp_corners_before,
        'own_corners_after': own_corners_after,
        'opponent_corners_after': opp_corners_after,
        'own_frontier_before': own_frontier_before,
        'own_frontier_after': own_frontier_after,
        'own_frontier_delta': frontier_delta,
        'opponent_frontier_before': opp_frontier_before,
        'opponent_frontier_after': opp_frontier_after,
        'is_corner_move': point in CORNERS,
        'is_pass': bool(played.get('pass')),
    }
    return features, reasons


def _game_metadata(record: Mapping[str, object]) -> dict[str, object]:
    """分析行へ埋め込む対局識別・除外・結果情報を返す。"""
    generation = record.get('server_generation')
    game_id = record.get('game_id')
    opponent = record.get('opponent')
    result = record.get('result')
    return {
        'game_key': f'{generation}/{game_id}',
        'server_generation': generation,
        'game_id': game_id,
        'date': record.get('date'),
        'ranger_color': record.get('ranger_color'),
        'opponent': opponent,
        'result': result,
        'analysis_eligible': record.get('analysis_eligible'),
        'exclusion_reasons': record.get('exclusion_reasons', []),
        'termination': record.get('termination'),
    }


def _analysis_index(
    analysis_rows: Sequence[Mapping[str, object]],
) -> dict[tuple[str, int], Mapping[str, object]]:
    """analysis.jsonの行をゲームキーとplyで引ける索引にする。"""
    index: dict[tuple[str, int], Mapping[str, object]] = {}
    for row in analysis_rows:
        game_key = row.get('game_key')
        ply = row.get('ply')
        if isinstance(game_key, str) and type(ply) is int:
            index[(game_key, ply)] = row
    return index


def _augment_with_analysis(
    game_key: str,
    ply: int,
    states: Sequence[sgf.ReplayPosition],
    analysis: Mapping[tuple[str, int], Mapping[str, object]],
    reasons: list[str],
    features: dict[str, object],
) -> None:
    """保存済み参照・完全読み結果があれば評価急変などの候補理由を追加する。"""
    row = analysis.get((game_key, ply))
    if row is not None:
        reference = row.get('reference')
        if isinstance(reference, dict):
            ref_map = cast(dict[str, object], reference)
            if ref_map.get('match') is False:
                reasons.append('reference_mismatch')
            regret = ref_map.get('regret')
            if isinstance(regret, (int, float)) and regret >= REGRET_BLUNDER_THRESHOLD:
                reasons.append('large_regret')
            features['reference_regret'] = regret
        exact = row.get('exact')
        if isinstance(exact, dict):
            exact_map = cast(dict[str, object], exact)
            wdl_loss = exact_map.get('wdl_loss')
            if isinstance(wdl_loss, str) and wdl_loss:
                reasons.append('exact_wdl_loss')
            features['exact_status'] = exact_map.get('status')
            features['exact_wdl_loss'] = wdl_loss
        row_features = row.get('features')
        if isinstance(row_features, dict):
            features['analysis_features'] = row_features
    # 直前局面との参照推定値の変化を評価急変候補として記録する。
    previous = analysis.get((game_key, ply - 1))
    current_row = analysis.get((game_key, ply))
    if previous is not None and current_row is not None:
        prev_ref = previous.get('reference')
        cur_ref = current_row.get('reference')
        if isinstance(prev_ref, dict) and isinstance(cur_ref, dict):
            prev_values = cast(dict[str, object], prev_ref).get('black_value')
            cur_values = cast(dict[str, object], cur_ref).get('black_value')
            if isinstance(prev_values, (int, float)) and isinstance(cur_values, (int, float)):
                swing = abs(float(cur_values) - float(prev_values))
                features['evaluation_swing'] = swing
                if swing >= EVAL_SWING_THRESHOLD:
                    reasons.append('evaluation_swing')
        prev_exact = previous.get('exact')
        cur_exact = current_row.get('exact')
        if isinstance(prev_exact, dict) and isinstance(cur_exact, dict):
            prev_status = cast(dict[str, object], prev_exact).get('status')
            cur_status = cast(dict[str, object], cur_exact).get('status')
            if prev_status == 'verified' and cur_status == 'verified':
                prev_wdl = cast(dict[str, object], prev_exact).get('wdl_for_turn')
                cur_wdl = cast(dict[str, object], cur_exact).get('wdl_for_turn')
                # 手番が交互に変わるため、黒視点の勝敗へ揃えて比較する。
                prev_black = _black_wdl(prev_wdl, previous.get('turn'))
                cur_black = _black_wdl(cur_wdl, current_row.get('turn'))
                if prev_black != cur_black and prev_black is not None and cur_black is not None:
                    reasons.append('endgame_advantage_flip')
                    features['endgame_flip'] = [prev_black, cur_black]


def _black_wdl(wdl: object, turn: object) -> str | None:
    """手番視点WDLを黒視点W/L/Dへ揃える。"""
    if wdl not in ('W', 'L', 'D') or turn not in ('B', 'W'):
        return None
    if wdl == 'D':
        return 'D'
    winner = turn if wdl == 'W' else _other(turn)
    return 'B' if winner == 'B' else 'W'


def extract_critical(
    records: Sequence[tuple[Path, dict[str, object]]],
    *,
    analysis_rows: Sequence[Mapping[str, object]] = (),
    only_eligible: bool = True,
) -> dict[str, object]:
    """正規化棋譜からCritical候補局面を抽出する。

    特徴量の急変は候補抽出にだけ使い、敗着の断定には使わない。
    勝利・引き分け・敗戦の全対局を対象にする。
    """
    analysis = _analysis_index(analysis_rows)
    candidates: list[dict[str, object]] = []
    scanned_positions = 0
    games_scanned = 0
    skipped_excluded = 0
    diagnostics: list[dict[str, object]] = []
    for path, record in records:
        if only_eligible and record.get('analysis_eligible') is not True:
            skipped_excluded += 1
            continue
        try:
            states = sgf.replay_record(record)
        except sgf.SgfError as error:
            diagnostics.append({'file': path.as_posix(), 'reason': str(error)})
            continue
        moves_value = record.get('moves')
        if not isinstance(moves_value, list):
            continue
        moves = cast(list[object], moves_value)
        games_scanned += 1
        metadata = _game_metadata(record)
        game_key = cast(str, metadata['game_key'])
        for index, raw_move in enumerate(moves):
            if not isinstance(raw_move, dict):
                continue
            move = cast(dict[str, object], raw_move)
            pre = states[index]
            post = states[index + 1]
            ply = index + 1
            scanned_positions += 1
            features, reasons = _features_before_after(pre, move, post)
            _augment_with_analysis(game_key, ply, states, analysis, reasons, features)
            if not reasons:
                continue
            identity = position_identity(pre.board, pre.turn)
            move_value = move.get('move')
            played_move: list[int] | None = None
            if isinstance(move_value, list) and len(move_value) == 2:
                played_move = [cast(int, move_value[0]), cast(int, move_value[1])]
            candidates.append(
                {
                    **identity,
                    **metadata,
                    'ply': ply,
                    'board': list(pre.board),
                    'turn': pre.turn,
                    'played_move': played_move,
                    'played_pass': bool(move.get('pass')),
                    'reasons': sorted(set(reasons)),
                    'features': features,
                    'assertion': 'candidate_only_not_blame',
                }
            )
    return {
        'format_version': 1,
        'kind': 'game-analysis-extracted-positions',
        'dataset_role': 'development',
        'created_at': now_utc(),
        'games_scanned': games_scanned,
        'positions_scanned': scanned_positions,
        'skipped_excluded_games': skipped_excluded,
        'candidate_count': len(candidates),
        'candidates': candidates,
        'diagnostics': diagnostics,
        'notes': [
            '特徴量の急変は候補抽出だけに使い、敗着を断定しない。',
            '勝利・引き分け・敗戦の全対象対局を含める。',
        ],
    }


def reference_condition(
    depth: int,
    *,
    exact_max_empties: int = 6,
    exact_max_nodes: int = 1_500_000,
    exact_max_seconds: float = 45.0,
) -> dict[str, object]:
    """固定深度参照探索と終盤oracleの比較条件・source hashを返す。"""
    if type(depth) is not int or not 1 <= depth <= 8:
        raise ValueError('unsupported_reference_depth')
    return {
        'id': f'ga-ref-d{depth}-exact{exact_max_empties}',
        'kind': 'fixed-depth-reference',
        'engine': 'tools.search_quality.fixed_root_values',
        'evaluation': 'manual-mobility',
        'depth': depth,
        'scale': 'w0_estimate_with_terminal_bonus',
        'exact': {
            'max_empties': exact_max_empties,
            'max_nodes': exact_max_nodes,
            'max_seconds': exact_max_seconds,
            'oracle': 'tools.search_quality._bitboard_oracle',
        },
        'source_sha256': source_sha256(),
        'note': '有限深度参照は条件付き推定値であり、真の最善手ではない。',
    }


def _reference_result(
    board: Sequence[str], turn: str, condition: Mapping[str, object]
) -> dict[str, object]:
    """固定深度参照を実行し、未完了・欠損を未確定として記録する。"""
    depth_value = condition.get('depth')
    if type(depth_value) is not int or not 1 <= depth_value <= 8:
        raise ValueError('unsupported_reference_depth')
    depth = depth_value
    legal = referee.legal_moves(board, turn)
    if not legal:
        return {
            'status': 'not_applicable_pass',
            'best_moves': [],
            'values': {},
            'completed_moves': [],
            'missing_moves': [],
            'best_value': None,
        }
    try:
        roots = sq.fixed_root_values(tuple(board), turn, max_depth=depth)
    except (ValueError, RuntimeError) as error:
        return {
            'status': 'unavailable',
            'reason': str(error),
            'best_moves': [],
            'values': {},
            'completed_moves': [],
            'missing_moves': [f'{x} {y}' for x, y in legal],
            'best_value': None,
        }
    values: dict[str, float | None] = {}
    completed: list[str] = []
    missing: list[str] = []
    for root in roots:
        move = root['move']
        key = f'{move[0]} {move[1]}'
        value = root['values'].get(str(depth))
        values[key] = value
        if value is None:
            missing.append(key)
        else:
            completed.append(key)
    available = {key: value for key, value in values.items() if value is not None}
    if not available:
        return {
            'status': 'unavailable',
            'reason': 'no_completed_root_values',
            'values': values,
            'best_moves': [],
            'best_value': None,
            'completed_moves': completed,
            'missing_moves': missing,
        }
    best_value = max(available.values())
    best_moves = sorted(key for key, value in available.items() if value == best_value)
    status = 'complete' if not missing and len(available) == len(legal) else 'partial'
    return {
        'status': status,
        'depth': depth,
        'values': values,
        'completed_moves': completed,
        'missing_moves': missing,
        'best_moves': best_moves,
        'best_value': best_value,
    }


def _exact_result(
    board: Sequence[str], turn: str, condition: Mapping[str, object]
) -> dict[str, object]:
    """終盤を独立refereeとBitboard oracleの双方で照合する。"""
    empties = sum(row.count('E') for row in board)
    exact = condition.get('exact')
    if not isinstance(exact, dict):
        return {'status': 'not_applicable', 'reason': 'no_exact_condition'}
    exact_map = cast(dict[str, object], exact)
    max_empties = exact_map.get('max_empties')
    if type(max_empties) is not int:
        return {'status': 'not_applicable', 'reason': 'invalid_exact_condition'}
    if empties > max_empties:
        return {
            'status': 'not_applicable',
            'reason': 'empties_exceed_limit',
            'empties': empties,
        }
    try:
        candidate = sq.exact_endgame(
            tuple(board),
            turn,
            max_empties=max_empties,
            max_nodes=cast(int, exact_map.get('max_nodes', 1_500_000)),
            max_seconds=cast(float, exact_map.get('max_seconds', 45.0)),
        )
    except sq.ExactSearchLimit as error:
        return {'status': 'search_limit', 'reason': str(error), 'empties': empties}
    except (ValueError, RuntimeError) as error:
        return {'status': 'unavailable', 'reason': str(error), 'empties': empties}
    oracle = sq._bitboard_oracle(tuple(board), turn)
    expected = (candidate['move_values'], candidate['margin'])
    verified = oracle == expected
    result: dict[str, object] = {
        'status': 'verified' if verified else 'oracle_disagrees',
        'move_values': candidate['move_values'],
        'optimal_moves': candidate['optimal_moves'],
        'margin': candidate['margin'],
        'wdl_for_turn': candidate['wdl'],
        'nodes': candidate['nodes'],
        'elapsed_ns': candidate['elapsed_ns'],
        'empties': empties,
    }
    if not verified:
        result['oracle_margin'] = oracle[1] if oracle is not None else None
    return result


def _selected_value(
    reference: Mapping[str, object], played: list[int] | None
) -> tuple[str | None, float | None, float | None, bool | None]:
    """参照値から実戦着手の値・Regret・最善一致を返す。"""
    status = reference.get('status')
    values = reference.get('values')
    best_value = reference.get('best_value')
    best_moves = reference.get('best_moves')
    if played is None:
        return None, None, None, None
    key = f'{played[0]} {played[1]}'
    if (
        status not in ('complete', 'partial')
        or not isinstance(values, dict)
        or not isinstance(best_moves, list)
    ):
        return key, None, None, None
    value = cast(dict[str, object], values).get(key)
    if (
        status != 'complete'
        or not isinstance(value, (int, float))
        or not isinstance(best_value, (int, float))
    ):
        return key, value if isinstance(value, (int, float)) else None, None, None
    return key, float(value), float(best_value) - float(value), key in best_moves


def _black_value(reference: Mapping[str, object], turn: str) -> float | None:
    """参照推定値を黒視点へ揃える。終局ボーナスを含む尺度は除外する。"""
    if reference.get('status') != 'complete':
        return None
    best = reference.get('best_value')
    values = reference.get('values')
    if not isinstance(best, (int, float)) or best >= 1000 or best <= -1000:
        return None
    if isinstance(values, dict) and any(
        isinstance(value, (int, float)) and abs(value) >= 1000
        for value in cast(dict[str, object], values).values()
    ):
        return None
    return float(best) if turn == 'B' else -float(best)


def analyze_position(
    position: Mapping[str, object], condition: Mapping[str, object]
) -> dict[str, object]:
    """1局面の参照探索・終盤oracle・観測事実を計算する。"""
    board_value = position.get('board')
    turn_value = position.get('turn')
    if not isinstance(board_value, list) or turn_value not in ('B', 'W'):
        raise ValueError('invalid_position')
    board = tuple(cast(list[str], board_value))
    turn = turn_value
    ai_engine.validate_position(board, turn)
    played_value = position.get('played_move')
    played: list[int] | None = None
    if isinstance(played_value, list) and len(played_value) == 2:
        played = [cast(int, played_value[0]), cast(int, played_value[1])]
    reference = _reference_result(board, turn, condition)
    exact = _exact_result(board, turn, condition)
    key, selected_value, regret, match = _selected_value(reference, played)
    reference['selected_move'] = key
    reference['selected_value'] = selected_value
    reference['regret'] = regret
    reference['match'] = match
    reference['black_value'] = _black_value(reference, turn)
    legal = referee.legal_moves(board, turn)
    selected_margin: int | None = None
    wdl_loss: str | None = None
    if exact.get('status') == 'verified' and played is not None and key is not None:
        move_values = exact.get('move_values')
        if isinstance(move_values, dict):
            value = cast(dict[str, object], move_values).get(key)
            if isinstance(value, int):
                selected_margin = value
                margin = exact.get('margin')
                if isinstance(margin, int):
                    wdl_loss = sq.wdl_loss(margin, value)
    exact['selected_margin'] = selected_margin
    exact['wdl_loss'] = wdl_loss
    exact['selected_move'] = key
    features_value = position.get('features')
    features = cast(dict[str, object], features_value) if isinstance(features_value, dict) else {}
    if isinstance(regret, (int, float)) and regret >= REGRET_BLUNDER_THRESHOLD:
        features['regret_blunder_threshold'] = True
    observations: list[str] = []
    if played is None:
        observations.append('played_pass')
    if reference.get('status') == 'partial':
        observations.append('reference_partial')
    elif reference.get('status') in ('unavailable',):
        observations.append('reference_unavailable')
    if match is False:
        observations.append('played_not_in_reference_best_set')
    if wdl_loss:
        observations.append('exact_wdl_loss:' + wdl_loss)
    result: dict[str, object] = {
        **{
            key_name: position.get(key_name)
            for key_name in (
                'position_id',
                'position_hash',
                'symmetry_key',
                'orbit_id',
                'game_key',
                'server_generation',
                'game_id',
                'date',
                'ranger_color',
                'opponent',
                'result',
                'analysis_eligible',
                'exclusion_reasons',
                'termination',
                'ply',
                'board',
                'turn',
                'played_move',
                'played_pass',
                'reasons',
            )
        },
        'features': features,
        'legal_moves': [[x, y] for x, y in legal],
        'reference': reference,
        'exact': exact,
        'observations': observations,
        'hypotheses': classify_position(
            {
                'position_id': position.get('position_id'),
                'reference': reference,
                'exact': exact,
                'played_move': played,
                'special_move_events': _special_move_events(features, turn),
            }
        ),
    }
    return result


def _special_move_events(features: Mapping[str, object], turn: str) -> list[dict[str, object]]:
    """特徴量から敗因分類へ渡す観測イベントを返す（因果ではない）。"""
    events: list[dict[str, object]] = []
    if features.get('own_frontier_delta') is not None:
        events.append(
            {
                'kind': 'frontier_delta',
                'value': features.get('own_frontier_delta'),
                'color': turn,
            }
        )
    if features.get('opponent_mobility_jump') is not None:
        events.append(
            {
                'kind': 'opponent_mobility_jump',
                'value': features.get('opponent_mobility_jump'),
                'color': turn,
            }
        )
    return events


def _hypothesis(
    category: str,
    label: str,
    status: str,
    *,
    observations: Sequence[str] = (),
    supporting: Sequence[str] = (),
    counter: Sequence[str] = (),
    untested: Sequence[str] = (),
) -> dict[str, object]:
    """敗因仮説1件を、因果断定なしの構造で返す。"""
    return {
        'category': category,
        'label': label,
        'hypothesis_only': True,
        'causal_claim': False,
        'status': status,
        'observations': list(observations),
        'supporting_comparisons': list(supporting),
        'counter_evidence': list(counter),
        'untested': list(untested),
    }


def classify_position(
    analysis: Mapping[str, object],
    comparisons: Mapping[str, Mapping[str, object]] | None = None,
) -> list[dict[str, object]]:
    """観測・比較結果を評価し、A〜Fの敗因仮説を根拠と未検証事項つきで返す。

    comparisonsは候補名→候補結果（move, completed_depth, stop_reasonなど）。
    単一棋譜・単一探索からカテゴリを確定しない。証拠不足は未検証とする。
    """
    reference = analysis.get('reference')
    exact = analysis.get('exact')
    reference_map = cast(dict[str, object], reference) if isinstance(reference, dict) else {}
    exact_map = cast(dict[str, object], exact) if isinstance(exact, dict) else {}
    ref_status = reference_map.get('status')
    ref_best_value = reference_map.get('best_moves')
    ref_best: list[object] = (
        cast(list[object], ref_best_value) if isinstance(ref_best_value, list) else []
    )
    match = reference_map.get('match')
    regret = reference_map.get('regret')
    depth_ref = reference_map.get('depth')
    exact_status = exact_map.get('status')
    wdl_loss = exact_map.get('wdl_loss')
    selected_exact = exact_map.get('selected_margin')
    exact_margin = exact_map.get('margin')
    observations: list[str] = []
    if ref_status in ('complete', 'partial'):
        observations.append(
            f'reference_status={ref_status},depth={depth_ref},match={match},regret={regret}'
        )
    else:
        observations.append(f'reference_status={ref_status}')
    if exact_status == 'verified':
        observations.append(
            f'exact_margin={exact_margin},selected_margin={selected_exact},wdl_loss={wdl_loss}'
        )
    else:
        observations.append(f'exact_status={exact_status}')
    if comparisons:
        for name, row in sorted(comparisons.items()):
            observations.append(
                f'candidate[{name}]:move={row.get("move")},depth={row.get("completed_depth")},'
                f'stop={row.get("stop_reason")},elapsed_ns={row.get("elapsed_ns")}'
            )

    hypotheses: list[dict[str, object]] = []

    # A: 探索深度不足
    support_a: list[str] = []
    counter_a: list[str] = []
    untested_a: list[str] = []
    if match is True:
        counter_a.append('played_move_in_reference_best_set')
    elif match is False and comparisons:
        ref_key = reference_map.get('selected_move')
        for name, row in sorted(comparisons.items()):
            candidate_move = row.get('move')
            candidate_key = (
                f'{cast(list[int], candidate_move)[0]} {cast(list[int], candidate_move)[1]}'
                if isinstance(candidate_move, list) and len(candidate_move) == 2
                else None
            )
            completed = row.get('completed_depth')
            if (
                reference_map.get('match') is False
                and candidate_key in ref_best
                and ref_key not in ref_best
            ):
                support_a.append(
                    f'candidate[{name}] chose reference-best move {candidate_key} at depth {completed}'
                )
            if isinstance(completed, int) and isinstance(depth_ref, int) and completed < depth_ref:
                support_a.append(
                    f'candidate[{name}] completed depth {completed} < reference depth {depth_ref}'
                )
            if candidate_key == ref_key and completed is not None:
                counter_a.append(
                    f'candidate[{name}] chose same move {candidate_key} at depth {completed}'
                )
        if not support_a and not counter_a:
            untested_a.append('no_candidate_comparison_for_depth_change')
    elif match is False:
        untested_a.append('no_deeper_search_comparison')
    if match is None:
        untested_a.append('reference_value_missing_or_incomplete')
    if match is True:
        status_a = 'contradicted'
    elif support_a and not counter_a:
        status_a = 'supported_by_comparison'
    elif support_a and counter_a:
        status_a = 'mixed_evidence'
    elif counter_a:
        status_a = 'contradicted'
    else:
        status_a = 'untested'
    hypotheses.append(
        _hypothesis(
            'A',
            '探索深度不足',
            status_a,
            observations=observations,
            supporting=support_a,
            counter=counter_a,
            untested=untested_a,
        )
    )

    # B: 評価関数の問題
    support_b: list[str] = []
    counter_b: list[str] = []
    untested_b: list[str] = []
    if exact_status == 'verified' and wdl_loss:
        support_b.append('same evaluation reference differs from exact oracle WDL outcome')
    elif exact_status in ('verified', 'oracle_disagrees'):
        counter_b.append('exact_oracle_and_selected_move_are_consistent')
    elif exact_status not in ('verified',):
        untested_b.append('exact_oracle_not_verified')
    if comparisons and match is False:
        candidate_moves = {
            f'{cast(list[int], row.get("move"))[0]} {cast(list[int], row.get("move"))[1]}'
            if isinstance(row.get('move'), list) and len(cast(list[int], row['move'])) == 2
            else None
            for row in comparisons.values()
        }
        candidate_moves.discard(None)
        if len(candidate_moves) == 1 and comparison_depths_differ(comparisons):
            updated = next(iter(candidate_moves))
            if updated == reference_map.get('selected_move'):
                support_b.append(
                    'deeper comparison on same evaluation made the same move as played; evaluation identifies the move as preferred'
                )
            elif updated in ref_best:
                support_b.append('deeper comparison on same evaluation moved toward reference best')
    if not support_b and not counter_b:
        untested_b.append('needs_evaluation_change_or_oracle_comparison')
    status_b = (
        'supported_by_comparison'
        if support_b and not counter_b
        else 'mixed_evidence'
        if support_b and counter_b
        else 'contradicted'
        if counter_b
        else 'untested'
    )
    hypotheses.append(
        _hypothesis(
            'B',
            '評価関数の問題',
            status_b,
            observations=observations,
            supporting=support_b,
            counter=counter_b,
            untested=untested_b,
        )
    )

    # C: Move Ordering・探索効率
    support_c: list[str] = []
    counter_c: list[str] = []
    untested_c: list[str] = []
    if comparisons:
        timed = [
            (name, row)
            for name, row in comparisons.items()
            if row.get('stop_reason') in ('time_limit', 'deadline', 'timeout')
        ]
        for name, row in timed:
            completed = row.get('completed_depth')
            if isinstance(completed, int) and isinstance(depth_ref, int) and completed <= depth_ref:
                support_c.append(
                    f'candidate[{name}] stopped by {row.get("stop_reason")} at completed depth {completed}'
                )
        nodes = {
            name: row.get('nodes')
            for name, row in comparisons.items()
            if isinstance(row.get('nodes'), int)
        }
        depths = {
            name: row.get('completed_depth')
            for name, row in comparisons.items()
            if isinstance(row.get('completed_depth'), int)
        }
        if len(set(nodes.values())) > 1 and len(set(depths.values())) == 1:
            support_c.append(f'same completed depth with different node counts: {nodes}')
        if not support_c and not timed:
            counter_c.append('no_timing_or_efficiency_evidence_in_comparisons')
        elif not support_c:
            untested_c.append('time_stop_without_completed_depth_shortfall')
    else:
        untested_c.append('no_candidate_profiling_comparison')
    status_c = (
        'supported_by_comparison'
        if support_c and not counter_c
        else 'mixed_evidence'
        if support_c and counter_c
        else 'contradicted'
        if counter_c
        else 'untested'
    )
    hypotheses.append(
        _hypothesis(
            'C',
            'Move Ordering・探索効率',
            status_c,
            observations=observations,
            supporting=support_c,
            counter=counter_c,
            untested=untested_c,
        )
    )

    # D: 終盤判断
    support_d: list[str] = []
    counter_d: list[str] = []
    untested_d: list[str] = []
    if exact_status == 'verified':
        if wdl_loss or (
            isinstance(selected_exact, int)
            and isinstance(exact_margin, int)
            and selected_exact < exact_margin
        ):
            support_d.append(
                f'exact oracle shows selected margin {selected_exact} < optimal {exact_margin}'
            )
        else:
            counter_d.append('selected move is optimal in verified exact oracle')
    else:
        untested_d.append(f'exact_status={exact_status}')
    status_d = (
        'supported_by_exact_oracle'
        if support_d and not counter_d
        else 'contradicted'
        if counter_d
        else 'untested'
    )
    hypotheses.append(
        _hypothesis(
            'D',
            '終盤判断',
            status_d,
            observations=observations,
            supporting=support_d,
            counter=counter_d,
            untested=untested_d,
        )
    )

    # E: 時間・プロトコル上の問題
    support_e: list[str] = []
    counter_e: list[str] = []
    untested_e: list[str] = []
    timing_rows: list[tuple[str, Mapping[str, object]]] = []
    if comparisons:
        for name, row in sorted(comparisons.items()):
            stop = row.get('stop_reason')
            status_field = row.get('status')
            if stop in ('time_limit', 'deadline', 'timeout') or status_field in (
                'protocol_error',
                'timeout',
                'illegal_move',
            ):
                timing_rows.append((name, row))
                support_e.append(
                    f'candidate[{name}] observation: stop_reason={stop}, status={status_field}'
                )
        if timing_rows:
            untested_e.append('timing observation is not sufficient to establish causation')
        else:
            counter_e.append('no_time_or_protocol_anomaly_observed_in_comparisons')
    else:
        untested_e.append('no_candidate_timing_comparison')
    hypotheses.append(
        _hypothesis(
            'E',
            '時間・プロトコル上の問題',
            'suspected_by_observation' if support_e else 'no_evidence' if counter_e else 'untested',
            observations=observations,
            supporting=support_e,
            counter=counter_e,
            untested=untested_e,
        )
    )

    # F: 複合要因・判定不能
    supported_categories = [
        item['category']
        for item in hypotheses
        if isinstance(item.get('status'), str)
        and cast(str, item['status']).startswith(('supported', 'suspected', 'mixed'))
    ]
    if len(supported_categories) >= 2:
        status_f, evidence_f = 'compound_multiple_hypotheses', supported_categories
    elif not supported_categories:
        status_f, evidence_f = 'undetermined_no_supported_hypothesis', []
    else:
        status_f, evidence_f = 'single_hypothesis_not_causal', supported_categories
    hypotheses.append(
        _hypothesis(
            'F',
            '複合要因・判定不能',
            status_f,
            observations=observations,
            supporting=[f'supported_or_suspected_categories={evidence_f}'],
            untested=['causal_relation_not_established_from_single_game_or_single_search'],
        )
    )
    return hypotheses


def comparison_depths_differ(comparisons: Mapping[str, Mapping[str, object]]) -> bool:
    """比較の完了深度が複数種に分かれるかを返す。"""
    depths = {
        row.get('completed_depth')
        for row in comparisons.values()
        if isinstance(row.get('completed_depth'), int)
    }
    return len(depths) > 1


def analyze_positions(
    positions: Sequence[Mapping[str, object]],
    condition: Mapping[str, object],
    *,
    output: Path | None = None,
    resume: bool = False,
) -> dict[str, object]:
    """局面列を参照探索・終盤oracleで解析し、中断・再開可能な結果を返す。"""
    scheduled = len(positions)
    completed: list[dict[str, object]] = []
    errors: list[dict[str, object]] = []
    schedule_payload = [
        {
            key: position.get(key)
            for key in (
                'position_id',
                'position_hash',
                'board',
                'turn',
                'played_move',
                'game_key',
                'ply',
            )
        }
        for position in positions
    ]
    identity = {
        'condition_sha256': hashlib.sha256(
            store.canonical_json(condition).encode('utf-8')
        ).hexdigest(),
        'schedule_sha256': hashlib.sha256(
            store.canonical_json(schedule_payload).encode('utf-8')
        ).hexdigest(),
        'scheduled': scheduled,
    }
    receipts_dir = output / 'receipts' if output is not None else None
    if output is not None:
        output.mkdir(parents=True, exist_ok=True)
        state_path = output / 'state.json'
        if state_path.exists() and not resume:
            raise ValueError('analysis_output_exists_use_resume')
        if resume and state_path.exists():
            existing = store.read_json_object(state_path)
            if existing.get('identity') != identity:
                raise ValueError('analysis_resume_identity_mismatch')

        def checkpoint(status: str) -> None:
            store.write_json(
                state_path,
                {
                    'kind': 'game-analysis-runner-state',
                    'identity': identity,
                    'status': status,
                    'scheduled': scheduled,
                    'completed': len(completed),
                    'errors': errors,
                    'updated_at': now_utc(),
                },
            )

        checkpoint('running')
    else:
        checkpoint = None  # type: ignore[assignment]
    try:
        for position in positions:
            position_id = position.get('position_id')
            if not isinstance(position_id, str):
                errors.append({'reason': 'missing_position_id'})
                continue
            played = position.get('played_move')
            key_payload = {
                'position_id': position_id,
                'position_hash': position.get('position_hash'),
                'turn': position.get('turn'),
                'played_move': played,
                'game_key': position.get('game_key'),
                'ply': position.get('ply'),
                'condition': identity['condition_sha256'],
            }
            receipt_key = hashlib.sha256(
                store.canonical_json(key_payload).encode('utf-8')
            ).hexdigest()
            receipt_path = (
                receipts_dir / f'receipt-{receipt_key[:24]}.json' if receipts_dir else None
            )
            if receipt_path is not None and receipt_path.exists():
                receipt = store.read_json_object(receipt_path)
                if receipt.get('receipt_key') != receipt_key:
                    raise ValueError('analysis_receipt_identity_mismatch')
                row = receipt.get('row')
                if isinstance(row, dict):
                    completed.append(cast(dict[str, object], row))
                    continue
            try:
                row = analyze_position(position, condition)
            except (ValueError, RuntimeError, KeyError) as error:
                errors.append({'position_id': position_id, 'reason': str(error)})
            else:
                if receipt_path is not None:
                    store.write_json(
                        receipt_path,
                        {'receipt_key': receipt_key, 'row': row, 'created_at': now_utc()},
                    )
                completed.append(row)
            if checkpoint is not None:
                checkpoint('running')
    except (KeyboardInterrupt, Exception):
        if checkpoint is not None:
            checkpoint('interrupted')
        raise
    result = {
        'format_version': 1,
        'kind': 'game-analysis-analysis',
        'dataset_role': 'development',
        'created_at': now_utc(),
        'condition': condition,
        'scheduled': scheduled,
        'completed': len(completed),
        'errors': errors,
        'rows': completed,
        'summary': summarize_analysis(completed),
    }
    if output is not None:
        store.write_json(output / 'analysis.json', result)
        store.write_json(
            output / 'state.json',
            {
                'kind': 'game-analysis-runner-state',
                'identity': identity,
                'status': 'partial' if errors else 'complete',
                'scheduled': scheduled,
                'completed': len(completed),
                'errors': errors,
                'updated_at': now_utc(),
            },
        )
        (output / 'analysis.md').write_text(render_analysis_markdown(result), encoding='utf-8')
    return result


def summarize_analysis(rows: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """参照一致率・Regret・完全読み・仮説集計を返す。"""
    references: list[Mapping[str, object]] = []
    exact_verified: list[Mapping[str, object]] = []
    regrets: list[float] = []
    matches: list[bool] = []
    for row in rows:
        reference = row.get('reference')
        if isinstance(reference, dict):
            ref = cast(dict[str, object], reference)
            references.append(ref)
            regret = ref.get('regret')
            if isinstance(regret, (int, float)):
                regrets.append(float(regret))
            if isinstance(ref.get('match'), bool):
                matches.append(cast(bool, ref['match']))
        exact = row.get('exact')
        if isinstance(exact, dict) and cast(dict[str, object], exact).get('status') == 'verified':
            exact_verified.append(cast(dict[str, object], exact))
    hypothesis_counts: dict[str, Counter[str]] = defaultdict(Counter)
    for row in rows:
        hypotheses = row.get('hypotheses')
        if isinstance(hypotheses, list):
            for item in hypotheses:
                if isinstance(item, dict):
                    cat = item.get('category')
                    status = item.get('status')
                    if isinstance(cat, str) and isinstance(status, str):
                        hypothesis_counts[cat][status] += 1
    return {
        'positions': len(rows),
        'reference_status': dict(Counter(str(ref.get('status')) for ref in references)),
        'reference_match': {
            'count': sum(matches),
            'denominator': len(matches),
            'rate': sum(matches) / len(matches) if matches else None,
        },
        'regret': {
            'count': len(regrets),
            'mean': statistics.mean(regrets) if regrets else None,
            'max': max(regrets) if regrets else None,
            'median': statistics.median(regrets) if regrets else None,
        },
        'exact_verified': len(exact_verified),
        'exact_wdl_losses': sum(1 for item in exact_verified if item.get('wdl_loss')),
        'hypothesis_status': {
            category: dict(counter) for category, counter in sorted(hypothesis_counts.items())
        },
        'undetermined_reference_count': sum(
            1 for ref in references if ref.get('status') in ('partial', 'unavailable')
        ),
    }


def render_analysis_markdown(result: Mapping[str, object]) -> str:
    """解析結果を人間向けMarkdownへ描画する。"""
    summary_value = result.get('summary')
    summary = cast(dict[str, object], summary_value) if isinstance(summary_value, dict) else {}
    lines = [
        '# Game Analysis 1 解析結果',
        '',
        f'- 作成日時(UTC): {result.get("created_at")}',
        f'- 予定局面数: {result.get("scheduled")}',
        f'- 完了局面数: {result.get("completed")}',
        f'- エラー件数: {len(cast(list[object], result.get("errors", [])))}',
        '',
        '## 集計',
        '',
        f'- 参照一致率: {json.dumps(summary.get("reference_match"), ensure_ascii=False)}',
        f'- Regret: {json.dumps(summary.get("regret"), ensure_ascii=False)}',
        f'- 完全読み検証済み: {summary.get("exact_verified")}',
        f'- 完全読みWDL損失: {summary.get("exact_wdl_losses")}',
        f'- 参照未確定: {summary.get("undetermined_reference_count")}',
        f'- 仮説分類: {json.dumps(summary.get("hypothesis_status"), ensure_ascii=False)}',
        '',
        '## 局面別 敗着候補一覧',
        '',
        '| game | ply | turn | played | ref_best | regret | match | exact | observations |',
        '|---|---:|---|---|---|---:|---|---|---|',
    ]
    rows = result.get('rows')
    if isinstance(rows, list):
        for raw_row in cast(list[object], rows):
            if not isinstance(raw_row, dict):
                continue
            row = cast(dict[str, object], raw_row)
            reference_value = row.get('reference')
            reference = (
                cast(dict[str, object], reference_value)
                if isinstance(reference_value, dict)
                else {}
            )
            exact_value = row.get('exact')
            exact = cast(dict[str, object], exact_value) if isinstance(exact_value, dict) else {}
            lines.append(
                '| {} | {} | {} | {} | {} | {} | {} | {} | {} |'.format(
                    row.get('game_key'),
                    row.get('ply'),
                    row.get('turn'),
                    row.get('played_move'),
                    reference.get('best_moves'),
                    reference.get('regret'),
                    reference.get('match'),
                    exact.get('status'),
                    ', '.join(str(x) for x in cast(list[object], row.get('observations', [])))
                    if isinstance(row.get('observations'), list)
                    else '',
                )
            )
    lines.extend(
        [
            '',
            '参照探索は有限深度の条件付き推定値である。敗因仮説は因果断定ではなく、'
            '観測事実・比較・反証・未検証事項を分けて記録する。',
            '',
        ]
    )
    return '\n'.join(lines)


def build_regression_benchmark(
    analysis_rows: Sequence[Mapping[str, object]],
    *,
    max_per_game: int = 1,
    strong_opponents: Sequence[str] = (),
    source_description: str = '',
) -> dict[str, object]:
    """解析済み局面から開発用回帰ベンチマークを生成する。

    D4対称キーで重複を排除し、同一対局由来の局面を独立サンプルとして扱わない。
    正式独立評価とは分離した開発用集合として保存する。
    """
    if max_per_game < 1:
        raise ValueError('max_per_game_must_be_positive')
    strong = {name.casefold() for name in strong_opponents}
    selected: dict[str, list[tuple[int, Mapping[str, object], list[str]]]] = defaultdict(list)
    skipped_excluded = 0
    for row in analysis_rows:
        if row.get('analysis_eligible') is not True:
            skipped_excluded += 1
            continue
        symmetry_key = row.get('symmetry_key')
        if not isinstance(symmetry_key, str):
            continue
        labels = regression_labels(row, strong)
        if not labels:
            continue
        ply_value = row.get('ply')
        ply = ply_value if isinstance(ply_value, int) else 0
        selected[symmetry_key].append((ply, row, labels))
    entries: list[dict[str, object]] = []
    per_game_count: Counter[tuple[object, object]] = Counter()
    # 対称重複は最も根拠の多い行を決定的に選び、同一対局の上限を超えない。
    for symmetry_key in sorted(selected):
        choices = sorted(
            selected[symmetry_key],
            key=lambda item: (
                -len(item[2]),
                str(item[1].get('game_key')),
                item[0],
            ),
        )
        kept_for_orbit = False
        for ply, row, labels in choices:
            game_identity = (row.get('server_generation'), row.get('game_id'))
            if per_game_count[game_identity] >= max_per_game:
                continue
            if kept_for_orbit:
                break
            per_game_count[game_identity] += 1
            kept_for_orbit = True
            entries.append(
                {
                    'entry_id': 'REG-' + symmetry_key[:12],
                    'position_id': row.get('position_id'),
                    'position_hash': row.get('position_hash'),
                    'symmetry_key': symmetry_key,
                    'orbit_id': row.get('orbit_id'),
                    'game_key': row.get('game_key'),
                    'server_generation': row.get('server_generation'),
                    'game_id': row.get('game_id'),
                    'game_dependency_group': f'{row.get("server_generation")}/{row.get("game_id")}',
                    'ply': row.get('ply'),
                    'board': row.get('board'),
                    'turn': row.get('turn'),
                    'played_move': row.get('played_move'),
                    'played_pass': row.get('played_pass'),
                    'ranger_color': row.get('ranger_color'),
                    'opponent': row.get('opponent'),
                    'result': row.get('result'),
                    'labels': labels,
                    'reasons': row.get('reasons', []),
                    'features': row.get('features', {}),
                    'reference': row.get('reference'),
                    'exact': row.get('exact'),
                    'source': {
                        'game_key': row.get('game_key'),
                        'ply': row.get('ply'),
                        'analysis_position_id': row.get('position_id'),
                    },
                }
            )
            break
    entries.sort(key=lambda item: (str(item['game_key']), int(cast(int, item['ply']))))
    for index, entry in enumerate(entries, start=1):
        entry['entry_id'] = f'REG-{index:04d}'
    return {
        'format_version': 1,
        'kind': 'game-analysis-regression-benchmark',
        'dataset_role': 'development_regression',
        'formal_independent_evaluation': False,
        'created_at': now_utc(),
        'source_description': source_description,
        'criteria': {
            'max_per_game': max_per_game,
            'strong_opponents': sorted(strong_opponents),
            'dedup': 'd4_symmetry_key',
            'game_dependency': 'at_most_max_per_game_per_game',
        },
        'count': len(entries),
        'skipped_excluded_rows': skipped_excluded,
        'entries': entries,
        'notes': [
            '開発用回帰ベンチマークであり、Candidate-Dなどの正式独立評価とは分離する。',
            '同一対局由来の局面は独立サンプルとして扱わない。',
        ],
    }


def regression_labels(row: Mapping[str, object], strong_opponents: set[str]) -> list[str]:
    """解析行から回帰ベンチマークの分類ラベルを返す。"""
    labels: list[str] = []
    reference_value = row.get('reference')
    reference = (
        cast(dict[str, object], reference_value) if isinstance(reference_value, dict) else {}
    )
    exact_value = row.get('exact')
    exact = cast(dict[str, object], exact_value) if isinstance(exact_value, dict) else {}
    if reference.get('match') is False:
        labels.append('reference_mismatch')
    regret = reference.get('regret')
    if isinstance(regret, (int, float)) and regret >= REGRET_BLUNDER_THRESHOLD:
        labels.append('known_blunder_candidate')
    if exact.get('status') == 'verified':
        labels.append('endgame_exact')
    if exact.get('wdl_loss'):
        labels.append('exact_wdl_loss')
    if reference.get('status') == 'partial':
        labels.append('reference_incomplete')
    if reference.get('match') is False and exact.get('status') != 'verified':
        labels.append('evaluation_or_depth_weakness_candidate')
    opponent_value = row.get('opponent')
    if isinstance(opponent_value, dict):
        opponent = cast(dict[str, object], opponent_value)
        name = opponent.get('name')
        if isinstance(name, str) and name.casefold() in strong_opponents:
            labels.append('strong_opponent')
    return sorted(set(labels))


def verify_benchmark(
    benchmark: Mapping[str, object],
    candidate_results: Sequence[Mapping[str, object]],
    *,
    candidate_name: str,
    budget: Mapping[str, object],
    source_hashes: Mapping[str, object],
) -> dict[str, object]:
    """回帰ベンチマーク上の候補結果から改善・退行・時間安全性を確認する。"""
    entries_value = benchmark.get('entries')
    entries = cast(list[object], entries_value) if isinstance(entries_value, list) else []
    index: dict[str, dict[str, object]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        item = cast(dict[str, object], entry)
        key = item.get('position_id')
        if isinstance(key, str):
            index[key] = item
    improved: list[dict[str, object]] = []
    worsened: list[dict[str, object]] = []
    unchanged: list[dict[str, object]] = []
    undetermined: list[dict[str, object]] = []
    time_violations: list[dict[str, object]] = []
    protocol_failures: list[dict[str, object]] = []
    limit_ns = budget.get('limit_ns') if budget.get('kind') == 'time' else None
    target_ns = budget.get('response_target_ns', limit_ns)
    for result in candidate_results:
        position_id = result.get('position_id')
        if not isinstance(position_id, str) or position_id not in index:
            undetermined.append({'position_id': position_id, 'reason': 'missing_benchmark_entry'})
            continue
        entry = index[position_id]
        if result.get('status') != 'ok':
            protocol_failures.append(
                {
                    'position_id': position_id,
                    'status': result.get('status'),
                    'reason': result.get('reason'),
                }
            )
            continue
        elapsed = result.get('elapsed_ns')
        if isinstance(limit_ns, int) and isinstance(elapsed, int):
            if elapsed > limit_ns:
                time_violations.append(
                    {'position_id': position_id, 'elapsed_ns': elapsed, 'limit_ns': limit_ns}
                )
            elif isinstance(target_ns, int) and elapsed > target_ns:
                time_violations.append(
                    {
                        'position_id': position_id,
                        'elapsed_ns': elapsed,
                        'response_target_ns': target_ns,
                        'kind': 'target_exceeded',
                    }
                )
        reference_value = entry.get('reference')
        reference = (
            cast(dict[str, object], reference_value) if isinstance(reference_value, dict) else {}
        )
        status = reference.get('status')
        values = reference.get('values')
        best_moves = reference.get('best_moves')
        played = entry.get('played_move')
        move = result.get('move')
        if status != 'complete' or not isinstance(values, dict) or not isinstance(best_moves, list):
            undetermined.append(
                {'position_id': position_id, 'reason': 'reference_incomplete_or_missing'}
            )
            continue
        values_map = cast(dict[str, object], values)
        new_key = _move_key(move)
        old_key = _move_key(played)
        if new_key is None:
            undetermined.append(
                {'position_id': position_id, 'reason': 'candidate_passed_or_missing_move'}
            )
            continue
        new_value = values_map.get(new_key)
        old_value = values_map.get(old_key) if old_key is not None else None
        if not isinstance(new_value, (int, float)):
            undetermined.append(
                {'position_id': position_id, 'reason': 'candidate_move_not_in_reference_values'}
            )
            continue
        best = reference.get('best_value')
        if not isinstance(best, (int, float)):
            undetermined.append({'position_id': position_id, 'reason': 'reference_best_missing'})
            continue
        new_regret = float(best) - float(new_value)
        old_regret = float(best) - float(old_value) if isinstance(old_value, (int, float)) else None
        row = {
            'position_id': position_id,
            'game_key': entry.get('game_key'),
            'old_move': old_key,
            'new_move': new_key,
            'reference_best_moves': best_moves,
            'old_regret': old_regret,
            'new_regret': new_regret,
            'old_match': old_key in best_moves if old_key is not None else None,
            'new_match': new_key in best_moves,
            'completed_depth': result.get('completed_depth'),
            'elapsed_ns': elapsed,
        }
        if old_regret is None:
            undetermined.append({**row, 'reason': 'baseline_regret_missing'})
            continue
        if new_regret < old_regret - 1e-9:
            improved.append(row)
        elif new_regret > old_regret + 1e-9:
            worsened.append(row)
        else:
            unchanged.append(row)
    evaluated = len(improved) + len(worsened) + len(unchanged)
    return {
        'format_version': 1,
        'kind': 'game-analysis-regression-verify',
        'dataset_role': 'development_regression',
        'formal_independent_evaluation': False,
        'created_at': now_utc(),
        'candidate': candidate_name,
        'budget': dict(budget),
        'source_sha256': dict(source_hashes),
        'benchmark_count': len(entries),
        'evaluated_count': evaluated,
        'improved': improved,
        'worsened': worsened,
        'unchanged': unchanged,
        'undetermined': undetermined,
        'time_safety': {
            'limit_ns': limit_ns,
            'response_target_ns': target_ns,
            'violations': time_violations,
            'protocol_failures': protocol_failures,
        },
        'reference_match_rate': {
            'count': sum(bool(item.get('new_match')) for item in improved + worsened + unchanged),
            'denominator': evaluated,
            'rate': (
                sum(bool(item.get('new_match')) for item in improved + worsened + unchanged)
                / evaluated
                if evaluated
                else None
            ),
        },
        'regret_improved': len(improved),
        'regressed': len(worsened),
    }


def _move_key(move: object) -> str | None:
    """着手表現 ``[x, y]`` または ``None`` を参照キーへ変換する。"""
    if isinstance(move, list) and len(move) == 2:
        coordinates = cast(list[object], move)
        if all(type(axis) is int for axis in coordinates):
            return f'{coordinates[0]} {coordinates[1]}'
    return None


def render_regression_markdown(benchmark: Mapping[str, object]) -> str:
    """回帰ベンチマークの要約をMarkdownへ描画する。"""
    entries_value = benchmark.get('entries')
    entries = cast(list[object], entries_value) if isinstance(entries_value, list) else []
    label_counts: Counter[str] = Counter()
    for entry in entries:
        if isinstance(entry, dict):
            labels = cast(dict[str, object], entry).get('labels')
            if isinstance(labels, list):
                label_counts.update(str(label) for label in cast(list[object], labels))
    lines = [
        '# Game Analysis 1 開発用回帰ベンチマーク',
        '',
        f'- 作成日時(UTC): {benchmark.get("created_at")}',
        f'- 局面数: {benchmark.get("count")}',
        f'- データ用途: {benchmark.get("dataset_role")}（正式独立評価ではない）',
        f'- ラベル件数: {json.dumps(dict(sorted(label_counts.items())), ensure_ascii=False)}',
        '',
        '| entry | game | ply | turn | labels |',
        '|---|---|---:|---|---|',
    ]
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        item = cast(dict[str, object], entry)
        lines.append(
            '| {} | {} | {} | {} | {} |'.format(
                item.get('entry_id'),
                item.get('game_key'),
                item.get('ply'),
                item.get('turn'),
                ', '.join(str(x) for x in cast(list[object], item.get('labels', [])))
                if isinstance(item.get('labels'), list)
                else '',
            )
        )
    lines.append('')
    return '\n'.join(lines)


def position_from_record(record: Mapping[str, object], ply: int) -> dict[str, object]:
    """正規化棋譜の1着手前局面を抽出用の辞書として返す（補助API）。"""
    states = sgf.replay_record(record)
    moves_value = record.get('moves')
    if not isinstance(moves_value, list):
        raise ValueError('invalid_moves')
    moves = cast(list[object], moves_value)
    if not 1 <= ply <= len(moves):
        raise ValueError('ply_out_of_range')
    raw_move = moves[ply - 1]
    if not isinstance(raw_move, dict):
        raise ValueError('invalid_move_entry')
    move = cast(dict[str, object], raw_move)
    pre, post = states[ply - 1], states[ply]
    features, reasons = _features_before_after(pre, move, post)
    identity = position_identity(pre.board, pre.turn)
    move_value = move.get('move')
    played: list[int] | None = None
    if isinstance(move_value, list) and len(move_value) == 2:
        played = [cast(int, move_value[0]), cast(int, move_value[1])]
    return {
        **identity,
        **_game_metadata(record),
        'ply': ply,
        'board': list(pre.board),
        'turn': pre.turn,
        'played_move': played,
        'played_pass': bool(move.get('pass')),
        'reasons': sorted(set(reasons)),
        'features': features,
        'assertion': 'candidate_only_not_blame',
    }
