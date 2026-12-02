"""Egaroucidの公開ZIPを監査し、手番相対のD4群を分離して固定標本を作る。"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
from hashlib import blake2b, file_digest, sha256
from heapq import heappush, heapreplace
import json
from pathlib import Path, PurePosixPath
from struct import Struct
from time import perf_counter
from typing import BinaryIO, Iterator, TypedDict, cast
from zipfile import ZipFile

from harness import openings, referee
from reversi_player.bitboard import BitPosition

RECORD = Struct('<QQf')
_PAIR = Struct('<QQ')
_RAW = Struct('<QQQQb')
_GROUP = Struct('<QQIqq')
_TRANS = [bytes.maketrans(b'XO-', t) for t in (b'100', b'010')]
_SHARDS = 128
_SPLITS = ('train', 'validation', 'test')
_AuditRecord = tuple[int, int, int, int, int]


class _ScanReport(TypedDict):
    """ZIP、教師行、石数別の確定した監査情報。"""

    rows: dict[str, int]
    stone_rows: dict[int, int]
    labels: dict[int, int]
    members: list[dict[str, object]]


def _flip_x(bits: int) -> int:
    """各行内の8ビットを左右反転する。"""
    bits = ((bits >> 1) & 0x5555555555555555) | ((bits & 0x5555555555555555) << 1)
    bits = ((bits >> 2) & 0x3333333333333333) | ((bits & 0x3333333333333333) << 2)
    return ((bits >> 4) & 0x0F0F0F0F0F0F0F0F) | ((bits & 0x0F0F0F0F0F0F0F0F) << 4)


def _flip_y(bits: int) -> int:
    """8行の順序を上下反転する。"""
    return int.from_bytes(bits.to_bytes(8, 'little'), 'big')


def _transpose(bits: int) -> int:
    """a1–h8対角線で座標を交換する。"""
    part = (bits ^ (bits << 28)) & 0x0F0F0F0F00000000
    bits ^= part ^ (part >> 28)
    part = (bits ^ (bits << 14)) & 0x3333000033330000
    bits ^= part ^ (part >> 14)
    part = (bits ^ (bits << 7)) & 0x5500550055005500
    return bits ^ part ^ (part >> 7)


def symmetries(bits: int) -> tuple[int, ...]:
    """固定順で全8方向のD4変換を返す。"""
    transposed = _transpose(bits)
    horiz = _flip_x(bits)
    transposed_horiz = _flip_x(transposed)
    return (
        bits,
        horiz,
        _flip_y(bits),
        _flip_y(horiz),
        transposed,
        transposed_horiz,
        _flip_y(transposed),
        _flip_y(transposed_horiz),
    )


def canonical(player: int, opponent: int) -> tuple[int, int]:
    """色を交換せず、全D4変換の辞書順最小を返す。"""
    return min(zip(symmetries(player), symmetries(opponent)))


def parse_position(line: bytes) -> tuple[int, int, int]:
    """公式の64文字盤面と整数教師を、手番側・相手側・石差として読む。"""
    parts = line.split()
    if len(parts) != 2 or len(parts[0]) != 64:
        raise ValueError('row_shape')
    board, encoded_score = parts
    if board.translate(None, b'XO-'):
        raise ValueError('board_symbol')
    if not encoded_score.removeprefix(b'-').isdigit():
        raise ValueError('score_syntax')
    score = int(encoded_score)
    if not -64 <= score <= 64:
        raise ValueError('score_range')
    a = int(board.translate(_TRANS[0])[::-1], 2)
    b = int(board.translate(_TRANS[1])[::-1], 2)
    if (a | b).bit_count() < 4:
        raise ValueError('occupied_range')
    return a, b, score


def _digest(path: Path) -> str:
    """大容量ファイルを一定のメモリ使用量でハッシュする。"""
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def _save(path: Path, data: object) -> None:
    """出力済みの記録を上書きせずにJSONを書き出す。"""
    with path.open('x', encoding='utf-8') as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write('\n')


def _rank(seed: bytes, a: int, b: int) -> int:
    """プラットフォームに依存しない分割・抽出用順位を求める。"""
    return int.from_bytes(blake2b(_PAIR.pack(a, b), digest_size=8, key=seed).digest(), 'big')


def _split(rank: int) -> str:
    """約80/10/10の候補集合に典型局面を割り当てる。"""
    bucket = rank % 100
    return 'train' if bucket < 80 else 'validation' if bucket < 90 else 'test'


def _protected(root: Path, prior: Path) -> tuple[set[tuple[int, int]], list[dict[str, object]]]:
    """既存の独立序盤とPhase 6.5凍結棋譜を評価値を使わずに除外用へ変換する。"""
    keys: set[tuple[int, int]] = set()
    sources: list[dict[str, object]] = []
    populations = [root / 'benchmark_sets/phase0/held_out.json']
    for folder in ('b10/io', 'c10/i0'):
        files = sorted((root / 'evaluation_results' / folder).glob('*.json'))
        if not files:
            raise ValueError('missing_protected_population:' + folder)
        populations.extend(files)
    for path in populations:
        population = openings.load_population(path)
        for entry in population['entries']:
            position = BitPosition.from_rows(tuple(entry['board']))
            pair = (position.black, position.white)
            keys.add(canonical(*(pair if entry['to_move'] == 'B' else pair[::-1])))
        sources.append(
            {'path': str(path), 'sha256': _digest(path), 'records': len(population['entries'])}
        )

    if _digest(prior) != '526fbe108908d5288b06f4a339acd7e5963655d9f51ca5030f11b023408787a3':
        raise ValueError('phase65_frozen_test_hash_mismatch')
    count = 0
    with prior.open('rb') as stream:
        for line in stream:
            _, _, _, raw_moves = json.loads(line)
            position = BitPosition.from_rows(referee.INITIAL_ROWS)
            turn = 'B'
            keys.add(canonical(position.black, position.white))
            for move in bytes.fromhex(raw_moves):
                if move != 64:
                    position = position.play(turn, (move % 8, move // 8))
                turn = 'W' if turn == 'B' else 'B'
                pair = (position.black, position.white)
                keys.add(canonical(*(pair if turn == 'B' else pair[::-1])))
            count += 1
    if count != 10241:
        raise ValueError(f'unexpected_phase65_frozen_test_size:{count}')
    sources.append({'path': str(prior), 'sha256': _digest(prior), 'games': count})
    return keys, sources


def _entries(stream: BinaryIO, fmt: Struct) -> Iterator[_AuditRecord]:
    """固定長ファイルを一定量ずつ読み、破損した終端を拒否する。"""
    while data := stream.read(fmt.size * 8192):
        if len(data) % fmt.size:
            raise ValueError('truncated_phase11_records')
        for row in fmt.iter_unpack(data):
            yield cast(_AuditRecord, row)


def _scan(
    archive: Path, runs: Path, seed: bytes, protected: set[tuple[int, int]], limit: int | None
) -> _ScanReport:
    """ZIPを直接走査し、正規化した鍵ごとに監査対象を同じ作業ファイルへ置く。"""
    counts: Counter[str] = Counter()
    by_stones: Counter[int] = Counter()
    labels: Counter[int] = Counter()
    member_meta: list[dict[str, object]] = []
    with ExitStack() as stack:
        files = [
            stack.enter_context((runs / f'raw-{i:03}.bin').open('xb', buffering=262144))
            for i in range(_SHARDS)
        ]
        zf = stack.enter_context(ZipFile(archive))
        members = sorted((m for m in zf.infolist() if not m.is_dir()), key=lambda m: m.filename)
        if not members or len({m.filename for m in members}) != len(members):
            raise ValueError('missing_or_duplicate_zip_members')
        for member in members:
            name = PurePosixPath(member.filename)
            if name.parent.name != '0001_egaroucid_7_5_1_lv17' or name.suffix != '.txt':
                if name.parent != PurePosixPath('.') or name.name not in {
                    'README_EN.md',
                    'README_EN.pdf',
                    'README_JA.md',
                    'README_JA.pdf',
                }:
                    raise ValueError('unrecognized_zip_member:' + member.filename)
                with zf.open(member) as handle:
                    documentation_digest = sha256(handle.read()).hexdigest()
                member_meta.append(
                    {
                        'member': member.filename,
                        'sha256': documentation_digest,
                        'kind': 'documentation',
                        'zip_crc32': member.CRC,
                        'uncompressed_bytes': member.file_size,
                    }
                )
                continue
            digest = sha256()
            rows = 0
            with zf.open(member) as handle:
                for line in handle:
                    rows += 1
                    counts['rows'] += 1
                    digest.update(line)
                    try:
                        a, b, score = parse_position(line)
                    except ValueError as error:
                        counts[str(error)] += 1
                        counts['invalid'] += 1
                    else:
                        stones = (a | b).bit_count()
                        by_stones[stones] += 1
                        labels[score] += 1
                        key = canonical(a, b)
                        if key in protected:
                            counts['protected_overlap'] += 1
                        else:
                            position = BitPosition(a, b)
                            if not position.legal_mask('B'):
                                if position.legal_mask('W'):
                                    counts['pass'] += 1
                                else:
                                    counts['terminal_excluded'] += 1
                                    if score != a.bit_count() - b.bit_count():
                                        counts['terminal_raw_disc_difference_mismatch'] += 1
                                    continue
                            rank = _rank(seed, *key)
                            files[rank >> 57].write(_RAW.pack(*key, a, b, score))
                            counts['eligible_rows'] += 1
                    if limit is not None and counts['rows'] >= limit:
                        break
            member_meta.append(
                {
                    'member': member.filename,
                    'rows': rows,
                    'sha256': digest.hexdigest(),
                    'zip_crc32': member.CRC,
                    'uncompressed_bytes': member.file_size,
                    'kind': 'teacher_rows',
                    'partial': limit is not None and counts['rows'] >= limit,
                }
            )
            print(f'{member.filename}: {counts["rows"]:,}', flush=True)
            if limit is not None and counts['rows'] >= limit:
                break
    return {
        'rows': dict(counts),
        'stone_rows': dict(by_stones),
        'labels': dict(labels),
        'members': member_meta,
    }


def _groups(runs: Path, seed: bytes) -> tuple[dict[str, Counter[int]], dict[str, int]]:
    """シャード内で完全重複を除き、D4群の教師の平均・分散を計算できる形にする。"""
    totals: Counter[str] = Counter()
    strata: dict[str, Counter[int]] = {split: Counter() for split in _SPLITS}
    with (
        (runs / 'groups.bin').open('xb') as out,
        (runs / 'conflicts.jsonl').open('x', encoding='ascii') as conflicts,
    ):
        for number in range(_SHARDS):
            all_scores: dict[tuple[int, int], list[int]] = {}
            exact = set()
            with (runs / f'raw-{number:03}.bin').open('rb') as handle:
                for a, b, raw_a, raw_b, value in _entries(handle, _RAW):
                    raw_key = (raw_a, raw_b, value)
                    if raw_key in exact:
                        totals['exact_duplicates'] += 1
                        continue
                    exact.add(raw_key)
                    aggregate = all_scores.setdefault((a, b), [0, 0, 0])
                    aggregate[0] += 1
                    aggregate[1] += value
                    aggregate[2] += value * value
            for (a, b), (count, score, squared) in all_scores.items():
                rank = _rank(seed, a, b)
                strata[_split(rank)][(a | b).bit_count()] += 1
                totals['groups'] += 1
                totals['d4_group_collapsed_rows'] += count - 1
                if count * squared > score * score:
                    totals['conflicting_groups'] += 1
                    conflicts.write(
                        json.dumps(
                            [
                                a,
                                b,
                                count,
                                score / count,
                                (count * squared - score * score) / count**2,
                            ]
                        )
                        + '\n'
                    )
                out.write(_GROUP.pack(a, b, count, score, squared))
            if number % 16 == 15:
                print(f'shards {number + 1}/{_SHARDS}, groups {totals["groups"]:,}', flush=True)
    return strata, dict(totals)


def _quota(available: Counter[int], size: int) -> dict[int, int]:
    """母集団の石数分布に比例配分し、最大剰余で指定件数に合わせる。"""
    total = sum(available.values())
    if size > total:
        raise ValueError('insufficient_stratum_population')
    quota = {stones: count * size // total for stones, count in available.items()}
    priority = sorted(available, key=lambda stones: (-(available[stones] * size % total), stones))
    for stones in priority[: size - sum(quota.values())]:
        quota[stones] += 1
    return quota


def _sample(
    runs: Path, seed: bytes, strata: dict[str, Counter[int]], sizes: dict[str, int]
) -> dict[str, dict[str, object]]:
    """石数別の固定ハッシュ順位から標本を抽出し、各分割の件数とハッシュを返す。"""
    allowed = {split: _quota(strata[split], sizes[split]) for split in _SPLITS}
    heaps: dict[tuple[str, int], list[tuple[int, int, int, int, int, int]]] = defaultdict(list)
    with (runs / 'groups.bin').open('rb') as handle:
        for a, b, count, total, squared in _entries(handle, _GROUP):
            r = _rank(seed, a, b)
            split, stones = _split(r), (a | b).bit_count()
            take = allowed[split][stones]
            if take:
                heap = heaps[(split, stones)]
                item = (-r, -a, -b, count, total, squared)
                if len(heap) < take:
                    heappush(heap, item)
                elif item > heap[0]:
                    heapreplace(heap, item)
    manifests = {}
    seen = set()
    for split in _SPLITS:
        record_path = runs / f'{split}.bin'
        groups = 0
        with record_path.open('xb') as out:
            for stones in sorted(allowed[split]):
                for _, rev_a, rev_b, count, total, _ in sorted(
                    heaps[(split, stones)], reverse=True
                ):
                    a, b = -rev_a, -rev_b
                    if (a, b) in seen:
                        raise ValueError('group_crosses_data_split')
                    seen.add((a, b))
                    out.write(RECORD.pack(a, b, total / count / 64))
                    groups += 1
        if groups != sizes[split]:
            raise ValueError('sample_size_mismatch')
        manifests[split] = {
            'file': record_path.name,
            'records': groups,
            'stone_counts': allowed[split],
            'sha256': _digest(record_path),
        }
    return manifests


def main() -> None:
    """数千行の形式確認の後、全ZIPを監査して分割を保全する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--zip', type=Path, required=True)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--phase65-test', type=Path)
    parser.add_argument('--probe', type=int)
    args = parser.parse_args()
    config = json.loads(args.config.read_bytes())
    seed = config['data']['seed'].to_bytes(8, 'little')
    start = perf_counter()
    args.out.mkdir(parents=True)
    root = Path(__file__).resolve().parents[1]
    keys: set[tuple[int, int]]
    provenance: list[dict[str, object]]
    if args.probe:
        keys, provenance = set(), []
    elif args.phase65_test is None:
        parser.error('--phase65-test is required for the complete audit')
    else:
        keys, provenance = _protected(root, args.phase65_test)
    print(f'protected keys: {len(keys):,}', flush=True)
    scan = _scan(args.zip, args.out, seed, keys, args.probe)
    _save(args.out / 'archive-audit.json', scan)
    if args.probe:
        if scan['rows'].get('invalid', 0):
            raise ValueError('probe_found_invalid_rows')
        return
    if scan['rows']['rows'] != config['teacher']['expected_rows']:
        raise ValueError('teacher_rows_differ_from_official_count')
    strata, duplicates = _groups(args.out, seed)
    files = _sample(args.out, seed, strata, {name: config['data'][name] for name in _SPLITS})
    manifest = {
        'version': 1,
        'source_url': config['teacher']['url'],
        'source_sha256': _digest(args.zip),
        'config_sha256': _digest(args.config),
        'seed': config['data']['seed'],
        'record': '<QQf',
        'target': 'side_to_move_score / 64',
        'label_provenance': {'4..15': 'search', '16..64': 'observed_self_play'},
        'game_ids': False,
        'protected_keys': len(keys),
        'protected_sources': provenance,
        'audit_sha256': _digest(args.out / 'archive-audit.json'),
        'conflicts_sha256': _digest(args.out / 'conflicts.jsonl'),
        'groups': duplicates,
        'strata': strata,
        'files': files,
        'elapsed_s': perf_counter() - start,
    }
    _save(args.out / 'manifest.json', manifest)
    print(json.dumps({'files': files, 'groups': duplicates}, ensure_ascii=True), flush=True)


if __name__ == '__main__':
    main()
