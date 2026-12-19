"""Reversi ArenaのSGFを解析し、正規化済み棋譜へ変換・検証する。

座標規約は次のとおり。
- SGFの2文字座標 ``xy`` は1文字目が列、2文字目が行で、``a`` が左上。
- 既存盤面は ``rows[y][x]`` で、xが列、yが行、左上が ``(0, 0)``。
- 着手は ``(x, y)`` の整数2要素、パスは ``None`` として表現する。
- 正規化棋譜の ``moves`` は ``{"ply", "color", "move", "pass"}`` の列で、
  盤面は ``initial_board`` から独立refereeで再生して得る。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import re
from typing import cast

from harness import referee

ALLOWED_PROPERTIES = frozenset(
    {'FF', 'GM', 'CA', 'SZ', 'AP', 'PB', 'PW', 'DT', 'RE', 'GC', 'AB', 'AW', 'B', 'W'}
)
HEADER_PROPERTIES = ('FF', 'GM', 'CA', 'SZ', 'AP', 'PB', 'PW', 'DT', 'RE', 'GC')
COLORS = ('B', 'W')
_RESULT_MARGIN = re.compile(r'([BW])\+(\d+)')
_RESULT_RESIGN = re.compile(r'([BW])\+R')
_LABEL = re.compile(r'^(.*?)\s*\(v(\d+)\)\s*$')


class SgfError(ValueError):
    """SGFまたはmanifestとの照合に失敗し、正規化できない棋譜異常。"""


@dataclass(frozen=True)
class SgfDocument:
    """単一の分岐なしSGFから取り出した属性と着手列。"""

    properties: dict[str, list[str]]
    moves: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class ReplayPosition:
    """着手前後の再生位置。``ply`` は再生済み着手数（0が初期局面）。"""

    ply: int
    board: tuple[str, ...]
    turn: str
    last_move: tuple[int, int] | None
    last_color: str | None
    last_pass: bool


def _parse_value(text: str, index: int) -> tuple[str, int]:
    """``[`` から始まるSGF属性値をエスケープ解除して読み取る。"""
    if index >= len(text) or text[index] != '[':
        raise SgfError('broken_sgf:expected_value')
    index += 1
    out: list[str] = []
    while index < len(text):
        ch = text[index]
        if ch == '\\':
            index += 1
            if index >= len(text):
                raise SgfError('broken_sgf:unterminated_escape')
            nxt = text[index]
            if nxt == '\r' and index + 1 < len(text) and text[index + 1] == '\n':
                index += 2
                continue
            if nxt == '\n':
                index += 1
                continue
            out.append(nxt)
            index += 1
        elif ch == ']':
            return ''.join(out), index + 1
        else:
            out.append(ch)
            index += 1
    raise SgfError('broken_sgf:unterminated_value')


def parse_sgf(text: str) -> SgfDocument:
    """単一分岐なしのSGFを解析し、属性と着手列を返す。"""
    index = 0
    length = len(text)
    while index < length and text[index].isspace():
        index += 1
    if index >= length or text[index] != '(':
        raise SgfError('broken_sgf:missing_root_open')
    index += 1
    all_properties: dict[str, list[str]] = {}
    moves: list[tuple[str, str]] = []
    seen_node = False
    while index < length:
        while index < length and text[index].isspace():
            index += 1
        if index >= length:
            raise SgfError('broken_sgf:missing_root_close')
        ch = text[index]
        if ch == ')':
            index += 1
            break
        if ch == '(':
            raise SgfError('unsupported_variation')
        if ch != ';':
            raise SgfError('broken_sgf:expected_node')
        seen_node = True
        index += 1
        node: dict[str, list[str]] = {}
        while index < length:
            while index < length and text[index].isspace():
                index += 1
            if index >= length:
                raise SgfError('broken_sgf:missing_root_close')
            if text[index] in ';()':
                break
            start = index
            while index < length and text[index].isalpha():
                index += 1
            identifier = text[start:index]
            if not identifier:
                raise SgfError('broken_sgf:expected_property')
            values: list[str] = []
            while True:
                while index < length and text[index].isspace():
                    index += 1
                if index >= length or text[index] != '[':
                    break
                value, index = _parse_value(text, index)
                values.append(value)
            if not values:
                raise SgfError(f'broken_sgf:missing_property_value:{identifier}')
            node.setdefault(identifier, []).extend(values)
        for identifier, values in node.items():
            if identifier not in ALLOWED_PROPERTIES:
                raise SgfError(f'unsupported_property:{identifier}')
            if identifier == 'B' or identifier == 'W':
                if len(values) != 1:
                    raise SgfError(f'invalid_move_property:{identifier}')
                moves.append((identifier, values[0]))
            else:
                if identifier in all_properties:
                    raise SgfError(f'duplicate_property:{identifier}')
                all_properties[identifier] = values
    if not seen_node:
        raise SgfError('broken_sgf:empty_tree')
    while index < length and text[index].isspace():
        index += 1
    if index != length:
        if text[index] == '(':
            raise SgfError('unsupported_collection')
        raise SgfError('broken_sgf:trailing_text')
    if not moves:
        raise SgfError('missing_data:moves')
    return SgfDocument(properties=all_properties, moves=tuple(moves))


def _single(properties: Mapping[str, list[str]], name: str) -> str:
    """単一値属性を返し、欠落・複数値をSgfErrorとする。"""
    values = properties.get(name)
    if not values:
        raise SgfError(f'missing_data:{name}')
    if len(values) != 1:
        raise SgfError(f'invalid_property:{name}')
    return values[0]


def parse_label(label: str) -> tuple[str, str]:
    """``name (v1)`` 形式を名前とバージョン表記へ分ける。"""
    match = _LABEL.match(label)
    if match is None:
        return label.strip(), ''
    return match.group(1).strip(), f'v{match.group(2)}'


def parse_result(raw: str) -> dict[str, object]:
    """勝敗表記を勝者・石差・種別へ正規化する。

    ``W+4`` は通常終局、``0``/``D``/``Draw`` は引き分け、``B+R`` は投了扱い。
    不明な表記は推測せずSgfErrorとする。
    """
    value = raw.strip()
    match = _RESULT_MARGIN.fullmatch(value)
    if match is not None:
        winner = match.group(1)
        margin = int(match.group(2))
        return {
            'raw': value,
            'kind': 'margin',
            'winner': winner,
            'winner_margin': margin,
            'black_minus_white': margin if winner == 'B' else -margin,
        }
    resign = _RESULT_RESIGN.fullmatch(value)
    if resign is not None:
        return {
            'raw': value,
            'kind': 'resignation',
            'winner': resign.group(1),
            'winner_margin': None,
            'black_minus_white': None,
        }
    if value in ('0', 'D', 'Draw', 'draw', 'Jigo'):
        return {
            'raw': value,
            'kind': 'draw',
            'winner': None,
            'winner_margin': 0,
            'black_minus_white': 0,
        }
    raise SgfError(f'unrecognized_result:{value}')


def _coord(value: str, *, allow_pass: bool) -> tuple[int, int] | None:
    """SGF座標を既存盤面の ``(x, y)`` へ変換する。空文字はパス。"""
    if value == '':
        if allow_pass:
            return None
        raise SgfError('invalid_coordinate:empty')
    if len(value) != 2:
        raise SgfError(f'invalid_coordinate:{value}')
    x = ord(value[0]) - ord('a')
    y = ord(value[1]) - ord('a')
    if not (0 <= x < 8 and 0 <= y < 8):
        raise SgfError(f'invalid_coordinate:{value}')
    return (x, y)


def _initial_board(properties: Mapping[str, list[str]], color: str) -> tuple[str, ...]:
    """AB/AWの初期石配置を盤面行へ写す。"""
    cells = [['E'] * 8 for _ in range(8)]
    for prop, stone in (('AB', 'B'), ('AW', 'W')):
        for value in properties.get(prop, []):
            for offset in range(0, len(value), 2):
                point = value[offset : offset + 2]
                if len(point) != 2:
                    raise SgfError(f'invalid_initial_coordinate:{point}')
                coordinate = _coord(point, allow_pass=False)
                assert coordinate is not None
                x, y = coordinate
                if cells[y][x] != 'E':
                    raise SgfError('overlapping_initial_stones')
                cells[y][x] = stone
    if not any(cell != 'E' for row in cells for cell in row):
        raise SgfError('missing_data:AB_AW')
    rows = tuple(''.join(row) for row in cells)
    if sum(cell != 'E' for row in cells for cell in row) < 4:
        raise SgfError('invalid_initial_board')
    try:
        referee.legal_moves(rows, color)
    except (ValueError, IndexError) as error:
        raise SgfError('invalid_initial_board') from error
    return rows


def build_moves(initial: Sequence[str], document: SgfDocument) -> list[dict[str, object]]:
    """着手列を検証し、交互手番・パス・終局規則に合う正規化movesを返す。"""
    board = tuple(initial)
    if len(board) != 8 or any(len(row) != 8 for row in board):
        raise SgfError('invalid_initial_board')
    turn = 'B'
    moves: list[dict[str, object]] = []
    for ply, (color, raw) in enumerate(document.moves, start=1):
        if color != turn:
            raise SgfError(f'turn_mismatch:ply={ply}')
        if referee.result(board) != 'NG':
            raise SgfError(f'move_after_terminal:ply={ply}')
        point = _coord(raw, allow_pass=True)
        pass_flag = point is None
        if pass_flag:
            if referee.legal_moves(board, color):
                raise SgfError(f'illegal_pass:ply={ply}')
            moves.append({'ply': ply, 'color': color, 'move': None, 'pass': True})
        else:
            assert point is not None
            try:
                board = referee.apply_move(board, color, point)
            except ValueError as error:
                raise SgfError(f'illegal_move:ply={ply}') from error
            moves.append(
                {
                    'ply': ply,
                    'color': color,
                    'move': [point[0], point[1]],
                    'pass': False,
                }
            )
        turn = 'W' if turn == 'B' else 'B'
    return moves


def replay_record(record: Mapping[str, object]) -> list[ReplayPosition]:
    """正規化済み棋譜を独立refereeで再生し、初期から最終までの位置を返す。"""
    board_value = record.get('initial_board')
    moves_value = record.get('moves')
    if not isinstance(board_value, list) or not all(isinstance(row, str) for row in board_value):
        raise SgfError('invalid_initial_board')
    board = tuple(cast(list[str], board_value))
    if len(board) != 8 or any(len(row) != 8 for row in board):
        raise SgfError('invalid_initial_board')
    if not isinstance(moves_value, list):
        raise SgfError('invalid_moves')
    states = [
        ReplayPosition(
            ply=0,
            board=board,
            turn='B',
            last_move=None,
            last_color=None,
            last_pass=False,
        )
    ]
    turn = 'B'
    last_move: tuple[int, int] | None = None
    last_color: str | None = None
    last_pass = False
    for ply, raw_move in enumerate(cast(list[object], moves_value), start=1):
        if not isinstance(raw_move, dict):
            raise SgfError(f'invalid_move_entry:ply={ply}')
        move = cast(dict[str, object], raw_move)
        color = move.get('color')
        pass_flag = move.get('pass')
        point = move.get('move')
        if color != turn or not isinstance(pass_flag, bool):
            raise SgfError(f'turn_mismatch:ply={ply}')
        if referee.result(board) != 'NG':
            raise SgfError(f'move_after_terminal:ply={ply}')
        if pass_flag:
            if point is not None or referee.legal_moves(board, color):
                raise SgfError(f'illegal_pass:ply={ply}')
            last_move = None
        else:
            if (
                not isinstance(point, list)
                or len(point) != 2
                or not all(type(axis) is int for axis in point)
            ):
                raise SgfError(f'invalid_coordinate:ply={ply}')
            coordinates = cast(list[int], point)
            move_point = (coordinates[0], coordinates[1])
            try:
                board = referee.apply_move(board, color, move_point)
            except ValueError as error:
                raise SgfError(f'illegal_move:ply={ply}') from error
            last_move = move_point
        last_color = color
        last_pass = pass_flag
        turn = 'W' if turn == 'B' else 'B'
        states.append(
            ReplayPosition(
                ply=ply,
                board=board,
                turn=turn,
                last_move=last_move,
                last_color=last_color,
                last_pass=last_pass,
            )
        )
    return states


def _board_result(board: Sequence[str]) -> tuple[str, int, int, int]:
    """最終盤面の勝者・黒石数・白石数・黒マイナス白を返す。"""
    black = sum(row.count('B') for row in board)
    white = sum(row.count('W') for row in board)
    diff = black - white
    winner = 'B' if diff > 0 else 'W' if diff < 0 else 'D'
    return winner, black, white, diff


def _materialize_status(raw: object) -> dict[str, object]:
    """manifestの一対局entryを検証可能な形で取り出す。"""
    if not isinstance(raw, dict):
        raise SgfError('missing_manifest_entry')
    entry = cast(dict[str, object], raw)
    for key in ('id', 'black', 'white', 'date', 'result', 'moves', 'passes', 'bytes', 'sha256'):
        if key not in entry or entry[key] is None:
            raise SgfError(f'missing_data:manifest.{key}')
    return entry


def _version_map(entry: Mapping[str, object]) -> dict[str, str]:
    """manifestのplayer_namesとplayer_version_idsから名前→version_idを作る。"""
    names = entry.get('player_names')
    versions = entry.get('player_version_ids')
    if not isinstance(names, list) or not isinstance(versions, list):
        return {}
    if len(names) != len(versions):
        return {}
    mapping: dict[str, str] = {}
    for name, version in zip(cast(list[object], names), cast(list[object], versions), strict=True):
        if isinstance(name, str) and isinstance(version, (str, int)):
            mapping[name.strip().casefold()] = str(version)
    return mapping


def normalize_game(
    sgf_bytes: bytes,
    manifest_entry: object,
    *,
    server_generation: str,
    zip_sha256: str,
    zip_filename: str,
    sgf_member: str,
    manifest_member: str,
    manifest_sha256: str,
    origin: str | None = None,
    manifest_started_at: str | None = None,
) -> dict[str, object]:
    """SGFとmanifest entryを照合し、統一形式の正規化棋譜を返す。

    破損・不正手・manifest不一致・中断などはSgfErrorとし、呼出側で隔離する。
    原本bytesは変更しない。``analysis_eligible`` はlevel0/level1戦だけを除外する。
    """
    try:
        text = sgf_bytes.decode('utf-8')
    except UnicodeDecodeError as error:
        raise SgfError('broken_sgf:invalid_utf8') from error
    entry = _materialize_status(manifest_entry)
    document = parse_sgf(text)
    props = document.properties

    headers = {
        'FF': _single(props, 'FF'),
        'GM': _single(props, 'GM'),
        'CA': _single(props, 'CA'),
        'SZ': _single(props, 'SZ'),
    }
    if headers['FF'] != '4':
        raise SgfError(f'invalid_sgf_header:FF={headers["FF"]}')
    if headers['GM'] != '2':
        raise SgfError(f'invalid_sgf_header:GM={headers["GM"]}')
    if headers['SZ'] != '8':
        raise SgfError(f'invalid_sgf_header:SZ={headers["SZ"]}')
    if headers['CA'].upper().replace('-', '') != 'UTF8':
        raise SgfError(f'invalid_sgf_header:CA={headers["CA"]}')

    game_id = str(entry['id'])
    manifest_filename = entry.get('filename')
    if isinstance(manifest_filename, str) and manifest_filename != sgf_member:
        raise SgfError('manifest_filename_mismatch')
    sgf_game_id = _single(props, 'GC')
    if sgf_game_id != f'game_id={game_id}' and sgf_game_id != game_id:
        raise SgfError('game_id_mismatch')

    actual_sha = hashlib.sha256(sgf_bytes).hexdigest()
    expected_sha = entry['sha256']
    if not isinstance(expected_sha, str) or actual_sha != expected_sha:
        raise SgfError('manifest_sha256_mismatch')
    expected_bytes = entry['bytes']
    if type(expected_bytes) is not int or expected_bytes != len(sgf_bytes):
        raise SgfError('manifest_bytes_mismatch')

    pb = _single(props, 'PB')
    pw = _single(props, 'PW')
    if pb != entry['black'] or pw != entry['white']:
        raise SgfError('player_mismatch')
    date = _single(props, 'DT')
    if date != entry['date']:
        raise SgfError('date_mismatch')

    sgf_result_raw = _single(props, 'RE')
    manifest_result_raw = entry['result']
    if not isinstance(manifest_result_raw, str) or sgf_result_raw != manifest_result_raw:
        raise SgfError('result_mismatch')
    result = parse_result(sgf_result_raw)

    initial = _initial_board(props, 'B')
    moves = build_moves(initial, document)
    actual_moves = entry['moves']
    actual_passes = entry['passes']
    pass_count = sum(1 for move in moves if move['pass'])
    # manifestの``moves``はパスを除く着手数とし、パスは``passes``で別に照合する。
    if type(actual_moves) is not int or actual_moves != len(moves) - pass_count:
        raise SgfError('manifest_move_count_mismatch')
    if type(actual_passes) is not int or actual_passes != pass_count:
        raise SgfError('manifest_pass_count_mismatch')

    states = replay_record({'initial_board': list(initial), 'moves': moves})
    final_state = states[-1]
    final_winner, black_count, white_count, diff = _board_result(final_state.board)
    terminal = referee.result(final_state.board) != 'NG'
    if not terminal:
        raise SgfError('incomplete_game')
    consecutive_pass = len(moves) >= 2 and bool(moves[-1]['pass']) and bool(moves[-2]['pass'])
    termination: dict[str, object] = {
        'kind': 'terminal',
        'terminal': True,
        'reason': 'consecutive_passes' if consecutive_pass else 'no_legal_moves',
        'final_black': black_count,
        'final_white': white_count,
        'black_minus_white': diff,
        'board_winner': final_winner,
    }
    if result['kind'] == 'margin':
        if result['winner'] != final_winner or result['winner_margin'] != abs(diff):
            raise SgfError('board_result_mismatch')
    elif result['kind'] == 'resignation':
        termination['kind'] = 'terminal_resignation'
        termination['reason'] = 'server_resignation'
    # 通常終局以外の石差だけでサーバーの勝敗を上書きしない。

    names = _version_map(entry)
    labels = {'B': pb, 'W': pw}
    players: dict[str, dict[str, object]] = {}
    for color in COLORS:
        label = labels[color]
        name, version = parse_label(label)
        if not name:
            raise SgfError(f'unknown_player:{color}')
        version_id = names.get(name.casefold())
        if version_id is None:
            raise SgfError(f'unknown_version:{name}')
        players[color] = {
            'label': label,
            'name': name,
            'version': version or None,
            'version_id': version_id,
            'is_ranger': name.casefold() == 'ranger',
        }
    ranger_colors = [color for color in COLORS if players[color]['is_ranger']]
    if len(ranger_colors) != 1:
        raise SgfError('unknown_player:ranger')
    ranger_color = ranger_colors[0]
    opponent_color = 'W' if ranger_color == 'B' else 'B'
    opponent = players[opponent_color]
    if opponent['is_ranger']:
        raise SgfError('unknown_player:ambiguous')

    excluded_reasons: list[str] = []
    baseline_names = {str(players[color]['name']).casefold() for color in COLORS}
    if entry.get('exclude_baseline_from_analysis') is True or baseline_names & {
        'level0',
        'level1',
    }:
        excluded_reasons.append('baseline_level_0_or_1')

    winner = result['winner']
    outcome: str | None
    if winner is None or winner == 'D':
        outcome = 'draw'
    elif winner == ranger_color:
        outcome = 'win'
    else:
        outcome = 'loss'

    diagnostics: list[str] = []
    if isinstance(manifest_started_at, str) and manifest_started_at:
        diagnostics.append('manifest_started_at_recorded')
    source_url = entry.get('source_url')
    state = entry.get('state')
    if state != 'downloaded':
        raise SgfError(f'download_state:{state}')

    header_values: dict[str, object] = {}
    for prop in HEADER_PROPERTIES:
        values = props.get(prop)
        if values is not None:
            header_values[prop] = values if len(values) > 1 else values[0]

    record: dict[str, object] = {
        'format_version': 1,
        'dataset_role': 'arena_game_record',
        'server_generation': server_generation,
        'game_id': game_id,
        'date': date,
        'black': players['B'],
        'white': players['W'],
        'ranger_color': ranger_color,
        'opponent': {
            'label': opponent['label'],
            'name': opponent['name'],
            'version': opponent['version'],
            'version_id': opponent['version_id'],
        },
        'result': {
            **result,
            'outcome_for_ranger': outcome,
            'source': 'manifest_and_sgf_agreed',
        },
        'termination': termination,
        'initial_board': list(initial),
        'moves': moves,
        'move_count': len(moves),
        'pass_count': pass_count,
        'analysis_eligible': not excluded_reasons,
        'exclusion_reasons': excluded_reasons,
        'diagnostics': diagnostics,
        'sgf_header': header_values,
        'source': {
            'zip_filename': zip_filename,
            'zip_sha256': zip_sha256,
            'sgf_member': sgf_member,
            'sgf_sha256': actual_sha,
            'manifest_member': manifest_member,
            'manifest_sha256': manifest_sha256,
            'origin': origin,
            'manifest_started_at': manifest_started_at,
            'source_url': source_url if isinstance(source_url, str) else None,
        },
        'provenance': {
            'parser': 'game_analysis_sgf_v1',
            'rules': 'harness.referee',
            'coordinate_mapping': 'SGF column-row to (x,y); rows[y][x]',
        },
    }
    return record
