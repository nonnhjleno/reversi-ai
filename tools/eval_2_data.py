"""Eval-1B台帳から、旧testを使わず開発用の教師付き局面を読み取る。"""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from hashlib import file_digest
from pathlib import Path
import re
import sqlite3

from reversi_player.bitboard import BitPosition
from tools.eval_1b_data import _key
from tools.phase11_data import canonical

_HASH = re.compile(r'[0-9a-f]{64}\Z')


@dataclass(frozen=True)
class Example:
    """手番視点に正規化された盤面、対局・cohort順序と教師石差。"""

    position_id: str
    game: str
    sequence: int
    board: BitPosition
    target: int


@dataclass(frozen=True)
class DevelopmentData:
    """旧testを含まないtrain・validationと除外件数。"""

    train: tuple[Example, ...]
    validation: tuple[Example, ...]
    excluded_train: int
    excluded_validation: int
    database_sha256: str


def _digest(path: Path) -> str:
    """台帳を変更せず実bytesのSHA-256を返す。"""
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def _read_split(
    db: sqlite3.Connection, split: str, limit: int, protected: frozenset[str]
) -> tuple[tuple[Example, ...], int]:
    """指定分割の固定順から保護対局を外し、欠落ラベルを拒否する。"""
    if split not in ('train', 'validation'):
        raise ValueError('invalid_development_split')
    query = (
        'SELECT c.seq,p.id,p.a,p.b,p.game,p.split,l.value '
        'FROM cohort c JOIN position p USING(id) '
        'LEFT JOIN label l ON l.id=c.id AND l.level=5 AND l.rank=0 '
        'WHERE c.split=? ORDER BY c.seq'
    )
    selected: list[Example] = []
    seen: set[str] = set()
    excluded = 0
    previous = 0
    for sequence, position_id, a, b, game, position_split, target in db.execute(query, (split,)):
        if type(sequence) is not int or sequence != previous + 1 or position_split != split:
            raise ValueError('invalid_cohort_sequence_or_split')
        previous = sequence
        if type(game) is not str or _HASH.fullmatch(game) is None:
            raise ValueError('invalid_game_id')
        if game in protected:
            excluded += 1
            continue
        if type(target) is not int or not -64 <= target <= 64:
            raise ValueError('missing_or_invalid_teacher')
        if type(position_id) is not str or position_id in seen:
            raise ValueError('invalid_or_duplicate_position')
        try:
            board = BitPosition(int(a, 16), int(b, 16))
        except (TypeError, ValueError) as error:
            raise ValueError('invalid_position_masks') from error
        if position_id != _key(*canonical(board.black, board.white)):
            raise ValueError('position_id_mismatch')
        seen.add(position_id)
        selected.append(Example(position_id, game, sequence, board, target))
        if len(selected) == limit:
            return tuple(selected), excluded
    raise ValueError('insufficient_labeled_positions')


def read_development(
    database: Path,
    expected_sha256: str,
    protected: frozenset[str],
    train_count: int,
    validation_count: int,
) -> DevelopmentData:
    """台帳hashを前後照合し、trainとvalidationの固定順だけを返す。"""
    if (
        type(expected_sha256) is not str
        or _HASH.fullmatch(expected_sha256) is None
        or type(protected) is not frozenset
        or any(type(game) is not str or _HASH.fullmatch(game) is None for game in protected)
        or type(train_count) is not int
        or train_count <= 0
        or type(validation_count) is not int
        or validation_count <= 0
    ):
        raise ValueError('invalid_development_request')
    path = database.resolve(strict=True)
    sidecars = tuple(Path(str(path) + suffix) for suffix in ('-wal', '-journal'))
    if any(sidecar.exists() for sidecar in sidecars):
        raise ValueError('database_has_sidecar')
    before = _digest(path)
    if before != expected_sha256:
        raise ValueError('database_hash_mismatch')
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        train, excluded_train = _read_split(db, 'train', train_count, protected)
        validation, excluded_validation = _read_split(db, 'validation', validation_count, protected)
    if {item.game for item in train} & {item.game for item in validation}:
        raise ValueError('development_game_overlap')
    if {item.position_id for item in train} & {item.position_id for item in validation}:
        raise ValueError('development_position_overlap')
    after = _digest(path)
    if any(sidecar.exists() for sidecar in sidecars):
        raise ValueError('database_has_sidecar')
    if before != after:
        raise ValueError('database_changed_during_read')
    return DevelopmentData(train, validation, excluded_train, excluded_validation, before)
