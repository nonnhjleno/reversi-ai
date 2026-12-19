"""Arena実戦棋譜ZIPの取込・局面抽出・参照解析を実行する入口。

原本ZIPは共有データ置場の ``raw/`` に保全し、正規化棋譜・索引・隔離記録を
``tools.game_analysis_store`` の契約に従って原子的に保存する。各処理は
再実行しても既存の原本・正規化データを上書きせず、内容不一致を競合として残す。
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import json
from pathlib import Path
from typing import cast
import zipfile

from tools import game_analysis_analysis as analysis
from tools import game_analysis_sgf as sgf
from tools import game_analysis_store as store

INDEX_FORMAT_VERSION = 1


def _index_documents(
    root: Path,
) -> tuple[
    dict[str, object],
    dict[str, object],
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
]:
    """既存索引を読み、書き戻し用の辞書と各記録リストを返す。"""
    zips_doc = store.load_index(root, 'zips')
    if not zips_doc:
        zips_doc = {
            'format_version': INDEX_FORMAT_VERSION,
            'kind': 'game-analysis-zip-catalog',
            'zips': [],
        }
    games_doc = store.load_index(root, 'games')
    if not games_doc:
        games_doc = {
            'format_version': INDEX_FORMAT_VERSION,
            'kind': 'game-analysis-games-index',
            'games': {},
        }
    duplicates_doc = store.load_index(root, 'duplicates')
    if not duplicates_doc:
        duplicates_doc = {
            'format_version': INDEX_FORMAT_VERSION,
            'kind': 'game-analysis-duplicates',
            'duplicates': [],
        }
    conflicts_doc = store.load_index(root, 'conflicts')
    if not conflicts_doc:
        conflicts_doc = {
            'format_version': INDEX_FORMAT_VERSION,
            'kind': 'game-analysis-conflicts',
            'conflicts': [],
        }
    diagnostics_doc = store.load_index(root, 'diagnostics')
    if not diagnostics_doc:
        diagnostics_doc = {
            'format_version': INDEX_FORMAT_VERSION,
            'kind': 'game-analysis-diagnostics',
            'diagnostics': [],
        }
    for name, doc, field in (
        ('zips', zips_doc, 'zips'),
        ('games', games_doc, 'games'),
        ('duplicates', duplicates_doc, 'duplicates'),
        ('conflicts', conflicts_doc, 'conflicts'),
        ('diagnostics', diagnostics_doc, 'diagnostics'),
    ):
        if not isinstance(doc.get(field), (list if name != 'games' else dict)):
            raise store.DataStoreError(f'invalid_index_shape:{name}')
    return (
        zips_doc,
        games_doc,
        cast(list[dict[str, object]], duplicates_doc['duplicates']),
        cast(list[dict[str, object]], conflicts_doc['conflicts']),
        cast(list[dict[str, object]], diagnostics_doc['diagnostics']),
    )


def _save_indices(
    root: Path,
    zips_doc: dict[str, object],
    games_doc: dict[str, object],
    duplicates: list[dict[str, object]],
    conflicts: list[dict[str, object]],
    diagnostics: list[dict[str, object]],
) -> None:
    """更新した5つの索引を原子的に保存する。"""
    store.save_index(root, 'zips', zips_doc)
    store.save_index(root, 'games', games_doc)
    store.save_index(
        root,
        'duplicates',
        {
            'format_version': INDEX_FORMAT_VERSION,
            'kind': 'game-analysis-duplicates',
            'duplicates': duplicates,
        },
    )
    store.save_index(
        root,
        'conflicts',
        {
            'format_version': INDEX_FORMAT_VERSION,
            'kind': 'game-analysis-conflicts',
            'conflicts': conflicts,
        },
    )
    store.save_index(
        root,
        'diagnostics',
        {
            'format_version': INDEX_FORMAT_VERSION,
            'kind': 'game-analysis-diagnostics',
            'diagnostics': diagnostics,
        },
    )


def _safe_member_name(name: str) -> bool:
    """ZIP内メンバーが単純なファイル名だけを指すかを返す。"""
    return bool(name) and '/' not in name and '\\' not in name and name not in ('.', '..')


def _safe_id(value: object) -> str:
    """隔離ファイル名に使うIDを安全な文字列へ変換する。"""
    text = str(value) if value is not None else 'unknown'
    cleaned = ''.join(ch if ch.isalnum() or ch in '-_' else '-' for ch in text)
    return cleaned or 'unknown'


def _read_manifest(archive: zipfile.ZipFile, member: str) -> dict[str, object]:
    """manifest JSONを読み、objectであることを確認する。"""
    try:
        raw = json.loads(archive.read(member).decode('utf-8'))
    except (KeyError, UnicodeDecodeError, json.JSONDecodeError, OSError) as error:
        raise store.DataStoreError(f'invalid_manifest:{member}') from error
    if not isinstance(raw, dict):
        raise store.DataStoreError(f'invalid_manifest:{member}')
    return cast(dict[str, object], raw)


def _quarantine(
    root: Path,
    generation: str,
    label: str,
    payload: Mapping[str, object],
    diagnostics: list[dict[str, object]],
) -> None:
    """正規化できない対局を診断記録として世代別に隔離する。"""
    digest = store.sha256_bytes(store.canonical_json(payload).encode('utf-8'))
    directory = store.quarantine_dir(root, generation)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f'{_safe_id(label)}-{digest[:12]}.json'
    store.write_json(path, {'format_version': INDEX_FORMAT_VERSION, **payload})
    diagnostics.append(
        {
            'kind': 'quarantine',
            'server_generation': generation,
            'label': label,
            'reason': payload.get('reason'),
            'path': path.relative_to(root).as_posix(),
        }
    )


def import_zip(zip_path: Path, *, data_root: Path | None = None) -> dict[str, object]:
    """ArenaのZIP原本を取り込み、正規化棋譜と各索引を保存する。

    同じZIP bytesが既に索引にあれば再処理せず既存記録を返す。同名で異なる
    bytesのZIPは原本を守るためDataStoreErrorとする。正規化できない対局は
    上書きせず隔離し、診断理由を残す。
    """
    root = data_root if data_root is not None else store.default_arena_root()
    store.ensure_layout(root)
    zip_bytes = zip_path.read_bytes()
    zip_sha256 = store.sha256_bytes(zip_bytes)
    zips_doc, games_doc, duplicates, conflicts, diagnostics = _index_documents(root)
    zips = cast(list[dict[str, object]], zips_doc['zips'])
    for existing in zips:
        if existing.get('zip_sha256') == zip_sha256:
            return {**existing, 'reused': True}
        if existing.get('zip_filename') == zip_path.name:
            raise store.DataStoreError('raw_zip_filename_conflict')
    raw_path = root / 'raw' / zip_path.name
    store.write_bytes_new(raw_path, zip_bytes)
    raw_relative = raw_path.relative_to(root).as_posix()

    try:
        archive = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as error:
        raise store.DataStoreError('invalid_zip') from error
    with archive:
        members = archive.namelist()
        if len(members) != len(set(members)):
            raise store.DataStoreError('duplicate_zip_members')
        manifest_members = sorted(
            name for name in members if name.startswith('manifest-') and name.endswith('.json')
        )
        if len(manifest_members) != 1:
            raise store.DataStoreError('manifest_member_count_invalid')
        manifest_member = manifest_members[0]
        manifest_bytes = archive.read(manifest_member)
        manifest_sha256 = store.sha256_bytes(manifest_bytes)
        manifest = _read_manifest(archive, manifest_member)
        if manifest.get('schema') != 1:
            raise store.DataStoreError('unsupported_manifest_schema')
        version_id = manifest.get('version_id')
        if isinstance(version_id, bool) or not isinstance(version_id, (str, int)):
            raise store.DataStoreError('missing_version_id')
        version_text = str(version_id).strip()
        if not version_text:
            raise store.DataStoreError('missing_version_id')
        generation = f'version-{version_text}'
        entries_value = manifest.get('games')
        if not isinstance(entries_value, list):
            raise store.DataStoreError('missing_manifest_games')
        entries = cast(list[object], entries_value)
        member_set = set(members)
        listed_members = {
            cast(dict[str, object], item).get('filename')
            for item in entries
            if isinstance(item, dict)
            and isinstance(cast(dict[str, object], item).get('filename'), str)
        }
        source_url = manifest.get('origin')
        origin = source_url if isinstance(source_url, str) else None
        started_at = manifest.get('started_at')
        started_text = started_at if isinstance(started_at, str) else None

        games = cast(dict[str, object], games_doc['games'])
        normalized_new = 0
        normalized_reused = 0
        quarantined = 0
        conflict_count = 0
        duplicate_count = 0
        seen_sgf: dict[str, str] = {}
        for item in entries:
            if not isinstance(item, dict):
                payload: dict[str, object] = {
                    'reason': 'invalid_manifest_entry',
                    'zip_sha256': zip_sha256,
                    'created_at': analysis.now_utc(),
                }
                _quarantine(root, generation, 'manifest-entry', payload, diagnostics)
                quarantined += 1
                continue
            entry = cast(dict[str, object], item)
            game_id_raw = entry.get('id')
            game_id = str(game_id_raw) if game_id_raw is not None else 'unknown'
            filename_raw = entry.get('filename')
            filename = filename_raw if isinstance(filename_raw, str) else ''
            if not _safe_member_name(filename):
                payload = {
                    'reason': 'invalid_sgf_member_name',
                    'game_id': game_id,
                    'filename': filename,
                    'zip_sha256': zip_sha256,
                    'created_at': analysis.now_utc(),
                }
                _quarantine(root, generation, game_id, payload, diagnostics)
                quarantined += 1
                continue
            if filename not in member_set:
                payload = {
                    'reason': 'missing_sgf_member',
                    'game_id': game_id,
                    'filename': filename,
                    'zip_sha256': zip_sha256,
                    'created_at': analysis.now_utc(),
                }
                _quarantine(root, generation, game_id, payload, diagnostics)
                quarantined += 1
                continue
            sgf_bytes = archive.read(filename)
            try:
                record = sgf.normalize_game(
                    sgf_bytes,
                    entry,
                    server_generation=generation,
                    zip_sha256=zip_sha256,
                    zip_filename=zip_path.name,
                    sgf_member=filename,
                    manifest_member=manifest_member,
                    manifest_sha256=manifest_sha256,
                    origin=origin,
                    manifest_started_at=started_text,
                )
            except sgf.SgfError as error:
                payload = {
                    'reason': str(error),
                    'game_id': game_id,
                    'filename': filename,
                    'sgf_sha256': store.sha256_bytes(sgf_bytes),
                    'zip_sha256': zip_sha256,
                    'manifest_entry': entry,
                    'created_at': analysis.now_utc(),
                }
                _quarantine(root, generation, game_id, payload, diagnostics)
                quarantined += 1
                continue
            normalized_game_id = str(record['game_id'])
            game_key = f'{generation}/{normalized_game_id}'
            source = record.get('source')
            sgf_sha = (
                cast(dict[str, object], source).get('sgf_sha256')
                if isinstance(source, dict)
                else None
            )
            if isinstance(sgf_sha, str):
                prior_key = seen_sgf.get(sgf_sha)
                if prior_key is not None and prior_key != game_key:
                    duplicates.append(
                        {
                            'kind': 'same_sgf_sha256',
                            'sgf_sha256': sgf_sha,
                            'game_keys': [prior_key, game_key],
                            'zip_sha256': zip_sha256,
                            'created_at': analysis.now_utc(),
                        }
                    )
                    duplicate_count += 1
                else:
                    seen_sgf[sgf_sha] = game_key
            normalized_path = store.normalized_path(root, generation, normalized_game_id)
            incoming_digest = store.sha256_bytes(store.canonical_json(record).encode('utf-8'))
            if normalized_path.exists():
                existing = store.read_json_object(normalized_path)
                existing_digest = store.sha256_bytes(store.canonical_json(existing).encode('utf-8'))
                if existing_digest != incoming_digest:
                    conflicts.append(
                        {
                            'kind': 'normalized_content_conflict',
                            'game_key': game_key,
                            'path': normalized_path.relative_to(root).as_posix(),
                            'existing_sha256': existing_digest,
                            'incoming_sha256': incoming_digest,
                            'incoming_zip_sha256': zip_sha256,
                            'created_at': analysis.now_utc(),
                        }
                    )
                    conflict_count += 1
                    diagnostics.append(
                        {
                            'kind': 'normalized_conflict',
                            'server_generation': generation,
                            'game_key': game_key,
                            'reason': 'normalized_content_conflict',
                        }
                    )
                    continue
                normalized_reused += 1
            else:
                store.write_json(normalized_path, record)
                normalized_new += 1
            games[game_key] = {
                'game_key': game_key,
                'server_generation': generation,
                'game_id': normalized_game_id,
                'path': normalized_path.relative_to(root).as_posix(),
                'sha256': incoming_digest,
                'sgf_sha256': sgf_sha,
                'date': record.get('date'),
                'ranger_color': record.get('ranger_color'),
                'opponent': record.get('opponent'),
                'result': record.get('result'),
                'analysis_eligible': record.get('analysis_eligible'),
                'exclusion_reasons': record.get('exclusion_reasons', []),
                'move_count': record.get('move_count'),
                'pass_count': record.get('pass_count'),
                'source_zip_sha256': zip_sha256,
            }

        for member in sorted(members):
            if member == manifest_member or member in listed_members:
                continue
            if member.casefold().endswith('.sgf'):
                payload = {
                    'reason': 'unlisted_sgf_member',
                    'filename': member,
                    'zip_sha256': zip_sha256,
                    'created_at': analysis.now_utc(),
                }
                _quarantine(root, generation, member, payload, diagnostics)
                quarantined += 1

        skipped = manifest.get('skipped_unfinished')
        if isinstance(skipped, list):
            for skip in cast(list[object], skipped):
                diagnostics.append(
                    {
                        'kind': 'manifest_skipped_unfinished',
                        'server_generation': generation,
                        'zip_sha256': zip_sha256,
                        'entry': skip,
                    }
                )
        manifest_errors = manifest.get('errors')
        if isinstance(manifest_errors, list):
            for manifest_error in cast(list[object], manifest_errors):
                diagnostics.append(
                    {
                        'kind': 'manifest_error',
                        'server_generation': generation,
                        'zip_sha256': zip_sha256,
                        'entry': manifest_error,
                    }
                )

        catalog_entry: dict[str, object] = {
            'format_version': INDEX_FORMAT_VERSION,
            'dataset_role': 'arena_raw_zip',
            'zip_sha256': zip_sha256,
            'zip_filename': zip_path.name,
            'raw_path': raw_relative,
            'server_generation': generation,
            'version_id': version_text,
            'origin': origin,
            'manifest_member': manifest_member,
            'manifest_sha256': manifest_sha256,
            'manifest_bytes': len(manifest_bytes),
            'manifest_started_at': started_text,
            'manifest_complete': manifest.get('complete'),
            'expected_game_count': manifest.get('expected_game_count'),
            'manifest_game_count': len(entries),
            'downloaded_count': manifest.get('downloaded'),
            'normalized_new': normalized_new,
            'normalized_reused': normalized_reused,
            'quarantined': quarantined,
            'duplicate_count': duplicate_count,
            'conflict_count': conflict_count,
            'ingested_at': analysis.now_utc(),
            'reused': False,
        }
        zips.append(catalog_entry)
        _save_indices(root, zips_doc, games_doc, duplicates, conflicts, diagnostics)
        return catalog_entry


def load_normalized_records(
    root: Path | None = None, *, server_generation: str | None = None
) -> list[tuple[Path, dict[str, object]]]:
    """共有データ置場から正規化済み棋譜を読み込む。"""
    arena_root = root if root is not None else store.default_arena_root()
    records = store.iter_normalized(arena_root)
    if server_generation is None:
        return records
    return [
        (path, record)
        for path, record in records
        if record.get('server_generation') == server_generation
    ]


def extract_from_store(
    *,
    data_root: Path | None = None,
    server_generation: str | None = None,
    only_eligible: bool = True,
    analysis_rows: list[dict[str, object]] | None = None,
    output: Path | None = None,
) -> dict[str, object]:
    """共有データ置場の全対象棋譜からCritical候補局面を抽出する。"""
    records = load_normalized_records(data_root, server_generation=server_generation)
    result = analysis.extract_critical(
        records,
        analysis_rows=analysis_rows or [],
        only_eligible=only_eligible,
    )
    if output is not None:
        store.write_json(output / 'extracted_positions.json', result)
        (output / 'extracted_positions.md').write_text(
            '\n'.join(
                [
                    '# Game Analysis 1 候補局面抽出',
                    '',
                    f'- 走査対局数: {result.get("games_scanned")}',
                    f'- 走査着手数: {result.get("positions_scanned")}',
                    f'- 除外対局数: {result.get("skipped_excluded_games")}',
                    f'- 候補局面数: {result.get("candidate_count")}',
                    f'- 診断件数: {len(cast(list[object], result.get("diagnostics", [])))}',
                    '',
                    '特徴量の急変は候補抽出だけに使い、敗着を断定しない。',
                    '',
                ]
            ),
            encoding='utf-8',
        )
    return result


def load_json_positions(path: Path) -> list[dict[str, object]]:
    """抽出結果または局面リストのJSONから局面列を取り出す。"""
    raw: object = json.loads(path.read_text(encoding='utf-8'))
    if isinstance(raw, dict):
        document = cast(dict[str, object], raw)
        for key in ('candidates', 'positions', 'rows'):
            value = document.get(key)
            if isinstance(value, list):
                return [
                    cast(dict[str, object], item)
                    for item in cast(list[object], value)
                    if isinstance(item, dict)
                ]
        raise ValueError('position_list_missing')
    if isinstance(raw, list):
        return [
            cast(dict[str, object], item)
            for item in cast(list[object], raw)
            if isinstance(item, dict)
        ]
    raise ValueError('invalid_position_file')


def run_analysis_file(
    input_path: Path,
    *,
    depth: int = 4,
    exact_max_empties: int = 6,
    exact_max_nodes: int = 1_500_000,
    exact_max_seconds: float = 45.0,
    output: Path | None = None,
    resume: bool = False,
) -> dict[str, object]:
    """局面ファイルを参照探索・終盤oracleで解析する。"""
    positions = load_json_positions(input_path)
    condition = analysis.reference_condition(
        depth,
        exact_max_empties=exact_max_empties,
        exact_max_nodes=exact_max_nodes,
        exact_max_seconds=exact_max_seconds,
    )
    return analysis.analyze_positions(positions, condition, output=output, resume=resume)


def build_benchmark_file(
    analysis_path: Path,
    *,
    output_dir: Path,
    max_per_game: int = 1,
    strong_opponents: list[str] | None = None,
    source_description: str = '',
) -> dict[str, object]:
    """解析結果JSONから開発用回帰ベンチマークを生成する。"""
    raw: object = json.loads(analysis_path.read_text(encoding='utf-8'))
    rows: list[dict[str, object]] = []
    if isinstance(raw, dict):
        value = cast(dict[str, object], raw).get('rows')
        if isinstance(value, list):
            rows = [
                cast(dict[str, object], item)
                for item in cast(list[object], value)
                if isinstance(item, dict)
            ]
    elif isinstance(raw, list):
        rows = [
            cast(dict[str, object], item)
            for item in cast(list[object], raw)
            if isinstance(item, dict)
        ]
    else:
        raise ValueError('invalid_analysis_file')
    benchmark = analysis.build_regression_benchmark(
        rows,
        max_per_game=max_per_game,
        strong_opponents=strong_opponents or [],
        source_description=source_description or analysis_path.name,
    )
    store.write_json(output_dir / 'regression_benchmark.json', benchmark)
    (output_dir / 'regression_benchmark.md').write_text(
        analysis.render_regression_markdown(benchmark), encoding='utf-8'
    )
    return benchmark


def _parser() -> argparse.ArgumentParser:
    """サブコマンド付きの引数解析器を返す。"""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)

    ingest = commands.add_parser('ingest', help='Arena ZIPを取り込む')
    ingest.add_argument('zip_path', type=Path)
    ingest.add_argument('--data-root', type=Path, default=None)

    extract = commands.add_parser('extract', help='候補局面を抽出する')
    extract.add_argument('--data-root', type=Path, default=None)
    extract.add_argument('--generation', default=None)
    extract.add_argument('--all-games', action='store_true')
    extract.add_argument('--analysis', type=Path, default=None)
    extract.add_argument('--output', type=Path, default=None)

    analyze = commands.add_parser('analyze', help='局面を参照探索で解析する')
    analyze.add_argument('positions', type=Path)
    analyze.add_argument('--depth', type=int, default=4)
    analyze.add_argument('--exact-max-empties', type=int, default=6)
    analyze.add_argument('--exact-max-nodes', type=int, default=1_500_000)
    analyze.add_argument('--exact-max-seconds', type=float, default=45.0)
    analyze.add_argument('--output', type=Path, default=None)
    analyze.add_argument('--resume', action='store_true')

    benchmark = commands.add_parser('benchmark', help='回帰ベンチマークを作る')
    benchmark.add_argument('analysis_path', type=Path)
    benchmark.add_argument('--output-dir', type=Path, required=True)
    benchmark.add_argument('--max-per-game', type=int, default=1)
    benchmark.add_argument('--strong-opponent', action='append', default=[])
    benchmark.add_argument('--description', default='')
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI引数を実行し、要約をJSONで標準出力へ出す。"""
    args = _parser().parse_args(argv)
    if args.command == 'ingest':
        result = import_zip(args.zip_path, data_root=args.data_root)
    elif args.command == 'extract':
        analysis_rows: list[dict[str, object]] = []
        if args.analysis is not None:
            raw: object = json.loads(args.analysis.read_text(encoding='utf-8'))
            if isinstance(raw, dict):
                value = cast(dict[str, object], raw).get('rows')
                if isinstance(value, list):
                    analysis_rows = [
                        cast(dict[str, object], item)
                        for item in cast(list[object], value)
                        if isinstance(item, dict)
                    ]
        extracted = extract_from_store(
            data_root=args.data_root,
            server_generation=args.generation,
            only_eligible=not args.all_games,
            analysis_rows=analysis_rows,
            output=args.output,
        )
        result = {
            'games_scanned': extracted.get('games_scanned'),
            'positions_scanned': extracted.get('positions_scanned'),
            'candidate_count': extracted.get('candidate_count'),
            'skipped_excluded_games': extracted.get('skipped_excluded_games'),
        }
    elif args.command == 'analyze':
        analyzed = run_analysis_file(
            args.positions,
            depth=args.depth,
            exact_max_empties=args.exact_max_empties,
            exact_max_nodes=args.exact_max_nodes,
            exact_max_seconds=args.exact_max_seconds,
            output=args.output,
            resume=args.resume,
        )
        result = {
            'scheduled': analyzed.get('scheduled'),
            'completed': analyzed.get('completed'),
            'errors': len(cast(list[object], analyzed.get('errors', []))),
            'summary': analyzed.get('summary'),
        }
    else:
        built = build_benchmark_file(
            args.analysis_path,
            output_dir=args.output_dir,
            max_per_game=args.max_per_game,
            strong_opponents=args.strong_opponent,
            source_description=args.description,
        )
        result = {
            'count': built.get('count'),
            'skipped_excluded_rows': built.get('skipped_excluded_rows'),
            'criteria': built.get('criteria'),
        }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
