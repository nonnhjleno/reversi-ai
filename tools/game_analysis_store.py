"""Arena実戦棋譜の共通データ置場と原子的なJSON入出力を扱う。

データ置場は各worktreeへ複製せず、リポジトリルートの ``research_data/arena/`` を
共有する。構成は ``raw/``（取得ZIP原本）、``normalized/``（正規化済み棋譜）、
``index/``（重複・管理情報）、``quarantine/``（破損・不一致データ）である。
``research_data/`` はGit管理外とし、原本ZIPと診断資産を長期保全する。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import cast

from tools.phase7_longrun_os import replace_json

ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT_ENV = 'REVERSI_GAME_DATA_ROOT'
SUBDIRECTORIES = ('raw', 'normalized', 'index', 'quarantine')
INDEX_FILES = {
    'zips': 'zip-catalog.json',
    'games': 'games.json',
    'duplicates': 'duplicates.json',
    'conflicts': 'conflicts.json',
    'diagnostics': 'diagnostics.json',
}


class DataStoreError(ValueError):
    """データ置場の配置・索引・記録が契約と一致しない。"""


def _shared_repository_root() -> Path:
    """worktreeから実行した場合も、共通データを持つリポジトリルートを返す。"""
    if ROOT.parent.name == 'worktrees' and ROOT.parent.parent.name == 'evaluation_results':
        return ROOT.parents[2]
    return ROOT


def default_arena_root() -> Path:
    """環境変数がなければ共通リポジトリの ``research_data/arena`` を返す。"""
    override = os.environ.get(DATA_ROOT_ENV)
    if override:
        return Path(override).expanduser().resolve()
    return (_shared_repository_root() / 'research_data' / 'arena').resolve()


def ensure_layout(root: Path) -> None:
    """共有データ置場の4つの領域を作成する。既存ファイルは変更しない。"""
    for name in SUBDIRECTORIES:
        (root / name).mkdir(parents=True, exist_ok=True)


def sha256_bytes(data: bytes) -> str:
    """bytesのSHA-256を小文字16進64桁で返す。"""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """実ファイルbytesのSHA-256を返す。"""
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json(value: object) -> str:
    """キー順と区切りを固定した機械可読JSON文字列を返す。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def write_json(path: Path, value: object) -> None:
    """同じ場所の一時ファイルからJSONを原子的に更新する。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_json(path, value)


def write_bytes_new(path: Path, data: bytes) -> bool:
    """新規ファイルとしてbytesを保存し、既存bytesと一致すれば再利用する。

    既存bytesが異なる場合は上書きせずDataStoreErrorとする。
    戻り値は新規に書き込んだときTrue、同じ内容が既にあったときFalse。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != data:
            raise DataStoreError(f'existing_bytes_changed:{path}')
        return False
    with path.open('xb') as stream:
        stream.write(data)
    return True


def read_json_object(path: Path) -> dict[str, object]:
    """JSON objectを読み、破損形式ならDataStoreErrorとする。"""
    try:
        value: object = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise DataStoreError(f'unreadable_json:{path}:{error}') from error
    if not isinstance(value, dict):
        raise DataStoreError(f'expected_json_object:{path}')
    return cast(dict[str, object], value)


def _read_index(root: Path, key: str) -> dict[str, object]:
    """索引JSONを読み、未作成なら空のobjectを返す。"""
    path = root / 'index' / INDEX_FILES[key]
    if not path.exists():
        return {}
    return read_json_object(path)


def _write_index(root: Path, key: str, value: dict[str, object]) -> None:
    """索引JSONを原子的に保存する。"""
    write_json(root / 'index' / INDEX_FILES[key], value)


def load_index(root: Path, key: str) -> dict[str, object]:
    """公開用の索引読込。未知のkeyはDataStoreErrorとする。"""
    if key not in INDEX_FILES:
        raise DataStoreError(f'unknown_index:{key}')
    return _read_index(root, key)


def save_index(root: Path, key: str, value: dict[str, object]) -> None:
    """公開用の索引保存。未知のkeyはDataStoreErrorとする。"""
    if key not in INDEX_FILES:
        raise DataStoreError(f'unknown_index:{key}')
    _write_index(root, key, value)


def generation_slug(server_generation: str) -> str:
    """サーバーデータ世代名を安全なディレクトリ名へ変換する。"""
    cleaned = ''.join(ch if ch.isalnum() or ch in '-_' else '-' for ch in server_generation)
    if not cleaned:
        raise DataStoreError('empty_server_generation')
    return cleaned


def normalized_path(root: Path, server_generation: str, game_id: str) -> Path:
    """正規化済み棋譜の保存先を返す。"""
    return root / 'normalized' / generation_slug(server_generation) / f'game-{game_id}.json'


def quarantine_dir(root: Path, server_generation: str) -> Path:
    """診断対象を保存する世代別ディレクトリを返す。"""
    return root / 'quarantine' / generation_slug(server_generation)


def iter_normalized(root: Path) -> list[tuple[Path, dict[str, object]]]:
    """正規化済み棋譜を世代・ファイル名順で読み込む。"""
    base = root / 'normalized'
    if not base.exists():
        return []
    result: list[tuple[Path, dict[str, object]]] = []
    for path in sorted(base.glob('*/game-*.json')):
        result.append((path, read_json_object(path)))
    return result


def get_record_string(record: dict[str, object], key: str) -> str:
    """正規化済みrecordsから必須文字列を取り出す。型不正はDataStoreErrorとする。"""
    value = record.get(key)
    if not isinstance(value, str):
        raise DataStoreError(f'missing_string_field:{key}')
    return value


def get_record_dict(record: dict[str, object], key: str) -> dict[str, object]:
    """正規化済みrecordsから必須objectを取り出す。"""
    value = record.get(key)
    if not isinstance(value, dict):
        raise DataStoreError(f'missing_object_field:{key}')
    return cast(dict[str, object], value)


def get_record_list(record: dict[str, object], key: str) -> list[object]:
    """正規化済みrecordsから必須listを取り出す。"""
    value = record.get(key)
    if not isinstance(value, list):
        raise DataStoreError(f'missing_list_field:{key}')
    return cast(list[object], value)
