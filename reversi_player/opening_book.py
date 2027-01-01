"""D4正規化と合法性検証を持つ、Ranger用の序盤定石Book。

Bookは「局面（黒石・白石・手番）」をキーに、候補手・重み・出典・生成条件を
保持する。盤面はD4対称の辞書順最小表現へ正規化して保存し、参照時は選んだ
対称変換の逆変換で実座標へ戻す。保存形式はJSON（gzip圧縮も読込可）とし、
読込時に版・盤面・重み・候補手の合法性を検査する。破損や未登録は例外を
呼出側へ漏らさず、安全なfallback情報として返すためのヘルパーも提供する。
"""

from __future__ import annotations

import gzip
import json
import math
import re
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from reversi_player.bitboard import BitPosition

Cell = tuple[int, int]
_HEX16 = re.compile(r'[0-9a-f]{16}\Z')
_TRANSFORMS: tuple[tuple[bool, bool, bool], ...] = tuple(
    (transpose, flip_x, flip_y)
    for transpose in (False, True)
    for flip_x in (False, True)
    for flip_y in (False, True)
)


class BookError(ValueError):
    """Bookの形式・内容・整合性が契約を満たさないことを示す。"""


def _transform_coordinate(move: Cell, transform: int) -> Cell:
    """座標を指定したD4変換で写した座標を返す。"""
    x, y = move
    transpose, flip_x, flip_y = _TRANSFORMS[transform]
    if transpose:
        x, y = y, x
    if flip_x:
        x = 7 - x
    if flip_y:
        y = 7 - y
    return x, y


def transform_move(move: Cell, transform: int) -> Cell:
    """元の盤面の座標を指定したD4変換後の座標へ写す。"""
    if (
        type(transform) is not int
        or not 0 <= transform < len(_TRANSFORMS)
        or type(move) is not tuple
        or len(move) != 2
        or any(type(axis) is not int or not 0 <= axis < 8 for axis in move)
    ):
        raise ValueError('invalid_transform_or_move')
    return _transform_coordinate(move, transform)


def inverse_transform_move(move: Cell, transform: int) -> Cell:
    """D4変換後の座標を元の盤面座標へ戻す。"""
    if (
        type(transform) is not int
        or not 0 <= transform < len(_TRANSFORMS)
        or type(move) is not tuple
        or len(move) != 2
        or any(type(axis) is not int or not 0 <= axis < 8 for axis in move)
    ):
        raise ValueError('invalid_transform_or_move')
    return _inverse_coordinate(move, transform)


def _inverse_coordinate(move: Cell, transform: int) -> Cell:
    """D4変換済みの座標を元の盤面座標へ戻す。"""
    x, y = move
    transpose, flip_x, flip_y = _TRANSFORMS[transform]
    if flip_x:
        x = 7 - x
    if flip_y:
        y = 7 - y
    if transpose:
        x, y = y, x
    return x, y


def _transform_index(index: int, transform: int) -> int:
    """ビット番号を指定したD4変換のビット番号へ写す。"""
    x, y = _transform_coordinate((index % 8, index // 8), transform)
    return y * 8 + x


_BYTE_TABLES: tuple[tuple[tuple[int, ...], ...], ...] = tuple(
    tuple(
        tuple(
            sum(
                1 << _transform_index(position * 8 + bit, transform)
                for bit in range(8)
                if value & (1 << bit)
            )
            for value in range(256)
        )
        for position in range(8)
    )
    for transform in range(len(_TRANSFORMS))
)


def _transform_bits(bits: int, transform: int) -> int:
    """8バイト表を使って64bit集合をD4変換する。"""
    table = _BYTE_TABLES[transform]
    result = 0
    for position in range(8):
        result |= table[position][(bits >> (8 * position)) & 0xFF]
    return result


def transform_board(black: int, white: int, transform: int) -> tuple[int, int]:
    """黒白集合を指定したD4変換後の集合へ写す。"""
    if (
        type(transform) is not int
        or not 0 <= transform < len(_TRANSFORMS)
        or type(black) is not int
        or type(white) is not int
        or black < 0
        or white < 0
        or black > (1 << 64) - 1
        or white > (1 << 64) - 1
    ):
        raise ValueError('invalid_board_or_transform')
    return _transform_bits(black, transform), _transform_bits(white, transform)


def canonical_board(black: int, white: int) -> tuple[int, int, int]:
    """黒白集合のD4正規形と、それを与える変換番号を返す。

    色交換は行わない。同一入力では最初に最小値へ到達した変換を返す。
    """
    best_black, best_white, best_transform = 0, 0, 0
    first = True
    for transform in range(len(_TRANSFORMS)):
        transformed_black = _transform_bits(black, transform)
        transformed_white = _transform_bits(white, transform)
        if first or (transformed_black, transformed_white) < (best_black, best_white):
            best_black, best_white = transformed_black, transformed_white
            best_transform = transform
            first = False
    return best_black, best_white, best_transform


def _entry_key(black: int, white: int, turn: str) -> str:
    """正規形の盤面と手番からBook索引キーを作る。"""
    canonical_black, canonical_white, _ = canonical_board(black, white)
    return f'{turn}:{canonical_black:016x}:{canonical_white:016x}'


def position_key(rows: tuple[str, ...], turn: str) -> str:
    """行形式盤面と手番から、D4対称形で共通のBook索引キーを返す。"""
    if turn not in ('B', 'W'):
        raise ValueError('invalid_turn')
    board = BitPosition.from_rows(rows)
    return _entry_key(board.black, board.white, turn)


@dataclass(frozen=True)
class BookMove:
    """正規化盤面における1候補手。"""

    move: Cell
    weight: int
    prior: float


@dataclass(frozen=True)
class BookEntry:
    """1局面に対する定石候補と出典・生成条件。"""

    black: int
    white: int
    turn: str
    moves: tuple[BookMove, ...]
    depth: int | None
    unit: str
    source: str

    @property
    def key(self) -> str:
        """正規化済み盤面の索引キーを返す。"""
        return f'{self.turn}:{self.black:016x}:{self.white:016x}'


@dataclass(frozen=True)
class BookHit:
    """実盤面へ逆変換した候補手と、適用したD4変換を保持する。"""

    key: str
    transform: int
    moves: tuple[BookMove, ...]
    source: str

    @property
    def top(self) -> BookMove | None:
        """最優先候補を返す。"""
        return self.moves[0] if self.moves else None


@dataclass(frozen=True)
class OpeningBook:
    """検証済みBook本体。entriesは正規化キーで引く不変写像。"""

    book_id: str
    provenance: dict[str, object]
    entries: dict[str, BookEntry]
    raw_sha256: str
    compressed: bool

    def lookup(self, rows: tuple[str, ...], turn: str) -> BookHit | None:
        """盤面と手番に対応する候補を、実座標へ戻して返す。

        未登録、候補なし、逆変換後の候補が実際の合法手でない場合はNoneを返す。
        """
        if turn not in ('B', 'W'):
            return None
        board = BitPosition.from_rows(rows)
        canonical_black, canonical_white, transform = canonical_board(board.black, board.white)
        key = f'{turn}:{canonical_black:016x}:{canonical_white:016x}'
        entry = self.entries.get(key)
        if entry is None:
            return None
        legal_mask = board.legal_mask(turn)
        converted: list[BookMove] = []
        seen: set[Cell] = set()
        for book_move in entry.moves:
            actual = _inverse_coordinate(book_move.move, transform)
            bit = 1 << (actual[1] * 8 + actual[0])
            if actual not in seen and legal_mask & bit:
                seen.add(actual)
                converted.append(BookMove(actual, book_move.weight, book_move.prior))
        if not converted:
            return None
        return BookHit(key, transform, tuple(converted), entry.source)

    def to_json_bytes(self) -> bytes:
        """決定的順序のBook JSONを返す。"""
        payload: dict[str, object] = {
            'format_version': 1,
            'book_id': self.book_id,
            'provenance': self.provenance,
            'entry_count': len(self.entries),
            'entries': [_entry_to_dict(entry) for _, entry in sorted(self.entries.items())],
        }
        return (json.dumps(payload, ensure_ascii=False, separators=(',', ':')) + '\n').encode(
            'utf-8'
        )


@dataclass(frozen=True)
class BookLoadResult:
    """安全な読込結果。失敗時も理由を保持し、呼出側の通常探索を妨げない。"""

    book: OpeningBook | None
    fallback_reason: str | None
    sha256: str | None


def _entry_to_dict(entry: BookEntry) -> dict[str, object]:
    """BookEntryをJSON化用の辞書へ変換する。"""
    return {
        'black': f'{entry.black:016x}',
        'white': f'{entry.white:016x}',
        'turn': entry.turn,
        'moves': [
            {'move': [item.move[0], item.move[1]], 'weight': item.weight, 'prior': item.prior}
            for item in entry.moves
        ],
        'depth': entry.depth,
        'unit': entry.unit,
        'source': entry.source,
    }


def _load_hex_board(value: object, field: str) -> int:
    """16進16桁の盤面表現を、64bit整数として検証する。"""
    if type(value) is not str or _HEX16.fullmatch(value) is None:
        raise BookError(f'invalid_{field}')
    return int(value, 16)


def _load_move(value: object) -> BookMove:
    """JSONの1候補手を検証し、BookMoveへ変換する。"""
    if type(value) is not dict:
        raise BookError('invalid_book_move')
    raw = cast(dict[str, object], value)
    move = raw.get('move')
    weight = raw.get('weight')
    prior = raw.get('prior')
    if (
        type(move) is not list
        or len(move) != 2
        or any(type(axis) is not int or not 0 <= axis < 8 for axis in cast(list[object], move))
    ):
        raise BookError('invalid_book_move_coordinate')
    if type(weight) is not int or weight <= 0:
        raise BookError('invalid_book_move_weight')
    if (
        isinstance(prior, bool)
        or not isinstance(prior, (int, float))
        or not math.isfinite(float(prior))
        or not 0.0 <= float(prior) <= 1.0
    ):
        raise BookError('invalid_book_move_prior')
    axes = cast(list[int], move)
    return BookMove((axes[0], axes[1]), weight, float(prior))


def _load_entry(value: object) -> BookEntry:
    """JSONの1局面を厳密に検査し、合法な候補だけを持つBookEntryを返す。"""
    if type(value) is not dict:
        raise BookError('invalid_book_entry')
    raw = cast(dict[str, object], value)
    black = _load_hex_board(raw.get('black'), 'black')
    white = _load_hex_board(raw.get('white'), 'white')
    turn = raw.get('turn')
    if turn not in ('B', 'W'):
        raise BookError('invalid_book_turn')
    if black & white:
        raise BookError('overlapping_book_stones')
    canonical_black, canonical_white, _ = canonical_board(black, white)
    if black != canonical_black or white != canonical_white:
        raise BookError('noncanonical_book_board')
    depth = raw.get('depth')
    if depth is not None and (type(depth) is not int or depth < 0):
        raise BookError('invalid_book_depth')
    unit = raw.get('unit')
    source = raw.get('source')
    if type(unit) is not str or type(source) is not str:
        raise BookError('invalid_book_metadata')
    moves_value = raw.get('moves')
    if type(moves_value) is not list or not moves_value:
        raise BookError('invalid_book_moves')
    board = BitPosition(black, white)
    legal_mask = board.legal_mask(str(turn))
    moves: list[BookMove] = []
    seen: set[Cell] = set()
    for item in cast(list[object], moves_value):
        book_move = _load_move(item)
        bit = 1 << (book_move.move[1] * 8 + book_move.move[0])
        if book_move.move in seen or not legal_mask & bit:
            raise BookError('illegal_or_duplicate_book_move')
        seen.add(book_move.move)
        moves.append(book_move)
    moves.sort(key=lambda item: (-item.weight, item.move[1], item.move[0]))
    return BookEntry(black, white, str(turn), tuple(moves), depth, unit, source)


def _decode_book(raw: bytes) -> tuple[bytes, bool]:
    """gzip圧縮を透過的に展開し、展開バイト列と圧縮有無を返す。"""
    if raw.startswith(b'\x1f\x8b'):
        try:
            return gzip.decompress(raw), True
        except (OSError, EOFError, zlib.error) as error:
            raise BookError('invalid_gzip_book') from error
    return raw, False


def load_book_bytes(raw: bytes, *, sha256: str) -> OpeningBook:
    """Bookバイト列を検証してOpeningBookを返す。不正はBookErrorにする。"""
    decoded, compressed = _decode_book(raw)
    try:
        value = json.loads(decoded.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise BookError('invalid_book_json') from error
    if type(value) is not dict:
        raise BookError('invalid_book_root')
    payload = cast(dict[str, object], value)
    if payload.get('format_version') != 1:
        raise BookError('unsupported_book_format')
    book_id = payload.get('book_id')
    provenance = payload.get('provenance')
    entries_value = payload.get('entries')
    if type(book_id) is not str or not book_id:
        raise BookError('invalid_book_id')
    if type(provenance) is not dict:
        raise BookError('invalid_book_provenance')
    if type(entries_value) is not list:
        raise BookError('invalid_book_entries')
    entries: dict[str, BookEntry] = {}
    for item in cast(list[object], entries_value):
        entry = _load_entry(item)
        if entry.key in entries:
            raise BookError('duplicate_book_entry')
        entries[entry.key] = entry
    entry_count = payload.get('entry_count')
    if type(entry_count) is not int or entry_count != len(entries):
        raise BookError('book_entry_count_mismatch')
    provenance_value = cast(dict[str, object], provenance)
    return OpeningBook(book_id, dict(provenance_value), entries, sha256, compressed)


def load_book_safe(
    path: Path,
    *,
    expected_sha256: str | None = None,
) -> BookLoadResult:
    """Bookファイルを読み、失敗しても例外を漏らさずfallback理由を返す。

    `expected_sha256` が指定された場合は実ファイルbytesのSHA-256と照合する。
    """
    from hashlib import sha256 as sha256_bytes

    try:
        raw = path.read_bytes()
    except OSError:
        return BookLoadResult(None, 'book_read_error', None)
    digest = sha256_bytes(raw).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        return BookLoadResult(None, 'book_sha256_mismatch', digest)
    try:
        book = load_book_bytes(raw, sha256=digest)
    except BookError as error:
        return BookLoadResult(None, f'book_invalid:{error}', digest)
    return BookLoadResult(book, None, digest)
