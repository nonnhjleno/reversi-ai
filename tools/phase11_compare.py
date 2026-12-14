"""Phase 11の研究候補を凍結版と対戦させ、開発用の原本と集計を保存する。"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from hashlib import file_digest, sha256
import json
from pathlib import Path
import random
from statistics import mean, median
import sys
from time import perf_counter
from typing import TYPE_CHECKING, TypedDict, cast
from zipfile import ZipFile

from harness import contracts, evaluate, openings, protocol, referee
from reversi_player.bitboard import BitPosition
from tools import development_pairs, phase7_longrun_os, phase9b_compare
from tools.phase11_data import RECORD, canonical

if TYPE_CHECKING:
    from collections.abc import Mapping
    from harness.contracts import _Game, _SourceReport


class _Setup(TypedDict):
    """研究対局の事前登録から読み出す設定。"""

    opening_seed: int
    selection_seed: int
    eval_seed: int
    bootstrap_seed: int
    internal_limit_ns: int
    external_startup_s: float
    routine_s: float
    genmove_external_s: float
    genmove_target_s: float
    max_pair_wall_s: float
    fixed_pairs: int
    time_pairs: int


class _SearchMeasure(TypedDict):
    """正式traceまたは研究診断で観測した探索量。"""

    nodes: int
    leaves: int
    completed_depth: int
    search_elapsed_ns: int


def _read_sha(path: Path) -> str:
    """実ファイルのSHA-256を返す。"""
    with path.open('rb') as handle:
        return file_digest(handle, 'sha256').hexdigest()


def _write(path: Path, value: object) -> None:
    """原記録と衝突しない新しいJSONを保存する。"""
    with path.open('x', encoding='utf-8') as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write('\n')


def _population(
    source: openings._Population, entries: list[openings._OpeningEntry]
) -> openings._Population:
    """合法性契約を通して、評価用の条件固定サブセットを作る。"""
    result = source.copy()
    result['entries'] = entries
    result['population_size'] = len(entries)
    result['population_hash'] = openings.digest(
        {k: v for k, v in result.items() if k != 'population_hash'}
    )
    return openings.validate_population(result)


def _opening_key(entry: openings._OpeningEntry) -> tuple[int, int]:
    """序盤と教師を同じ手番相対D4キーにそろえる。"""
    position = BitPosition.from_rows(tuple(entry['board']))
    ordered = (position.black, position.white)
    return canonical(*(ordered if entry['to_move'] == 'B' else ordered[::-1]))


def _register(root: Path, data: Path, out: Path, setup: _Setup) -> None:
    """成績を開く前に、相互に重ならない開発序盤を固定する。"""
    manifest = json.loads((data / 'manifest.json').read_bytes())
    if _read_sha(data / 'train.bin') != manifest['files']['train']['sha256']:
        raise ValueError('training_split_unchanged_required')
    train = {(x, y) for x, y, _ in RECORD.iter_unpack((data / 'train.bin').read_bytes())}
    protected = [
        root / 'benchmark_sets/phase0' / name for name in ('development.json', 'held_out.json')
    ]
    for folder in ('b10/o', 'b10/io', 'c10/p0', 'c10/d0', 'c10/i0'):
        protected.extend(sorted((root / 'evaluation_results' / folder).glob('*.json')))
    source = openings.generate_population(256, 12, setup['opening_seed'], exclude_paths=protected)
    good = [entry for entry in source['entries'] if _opening_key(entry) not in train]
    eligible = _population(source, good)
    chosen, selection = openings.select_entries(
        eligible, setup['fixed_pairs'] + setup['time_pairs'], setup['selection_seed']
    )
    out.mkdir(parents=True)
    _write(out / 'population.json', source)
    _write(out / 'eligible.json', eligible)
    _write(
        out / 'selection.json',
        {
            'selection': selection,
            'train_sha256': manifest['files']['train']['sha256'],
            'opening_placements': source['placements'],
            'intersections_excluded': len(source['entries']) - len(good),
            'excluded_sources': {str(path): _read_sha(path) for path in protected},
        },
    )
    start = 0
    for group, count in (('fixed', setup['fixed_pairs']), ('time', setup['time_pairs'])):
        target = out / group
        target.mkdir()
        for i, entry in enumerate(chosen[start : start + count], 1):
            _write(target / f'{i:02}.json', _population(source, [entry]))
        start += count


def _freeze(archive: Path, sha: str, target: Path) -> Path:
    """研究用ZIPを検査して新しい実行領域に展開する。"""
    if _read_sha(archive) != sha:
        raise ValueError('frozen_manual_mobility_sha256_mismatch')
    if target.exists():
        with ZipFile(archive) as bundle:
            for member in bundle.infolist():
                if _read_sha(target / member.filename) != sha256(bundle.read(member)).hexdigest():
                    raise ValueError('frozen_worktree_bytes_mismatch')
    else:
        target.mkdir()
        with ZipFile(archive) as bundle:
            for member in bundle.infolist():
                name = Path(member.filename)
                if member.is_dir() or name.name != member.filename:
                    raise ValueError('nested_frozen_runtime_member')
                with (target / name).open('xb') as stream:
                    stream.write(bundle.read(member))
    return target / 'reversi.py'


def _candidate(root: Path, model: Path, depth: int, out: Path) -> Path:
    """明示した研究モデルを、固定設定で通常プロトコルから起動する。"""
    settings = {
        'REVERSI_PHASE11_MODEL': str(model.resolve()),
        'REVERSI_PHASE11_MODEL_SHA256': _read_sha(model),
        'REVERSI_BOARD_BACKEND': 'bitboard',
        'REVERSI_MAX_DEPTH': str(depth),
    }
    script = out / 'candidate.py'
    runtime = root / 'reversi_player'
    code = f"""# Phase 11の事前登録した独立プロセス
import json
import os
import runpy
import sys
from uuid import uuid4
context = json.loads(os.environ.get('REVERSI_EVAL_TRACE_CONTEXT', '{{}}'))
if os.environ.get('REVERSI_EVAL_CONFIG'):
    with open(os.environ['REVERSI_EVAL_CONFIG'], encoding='utf-8') as source:
        config = json.load(source)
    if config['budget'] != {{'kind': 'unknown'}} or config['search']:
        raise ValueError('phase11_descriptor_requires_unknown')
for key in ('REVERSI_EVAL_CONFIG','REVERSI_EVAL_TRACE','REVERSI_EVAL_TRACE_CONTEXT'):
    os.environ.pop(key, None)
os.environ.update({settings!r})
os.environ['REVERSI_PHASE11_METRICS'] = {str(out)!r} + '/search-' + str(context.get('purpose', 'direct')) + '-' + str(context.get('leg', 'x')) + '-' + uuid4().hex + '.jsonl'
sys.path.insert(0, {str(runtime)!r})
runpy.run_path({str(runtime / 'reversi.py')!r}, run_name='__main__')
"""
    with script.open('x', encoding='utf-8') as handle:
        handle.write(code)
    return script


def _interval(pairs: list[float], seed: int) -> list[float] | None:
    """先後を崩さず序盤ペア単位の参考95%区間を計算する。"""
    if len(pairs) < 2:
        return None
    rng = random.Random(seed)
    samples = sorted(mean(rng.choices(pairs, k=len(pairs))) for _ in range(10_000))
    return [0.0 + samples[249], 0.0 + samples[9749]]


def _search_summary(rows: list[_SearchMeasure], depth: int) -> dict[str, object]:
    """完了深度、ノード、葉、内部探索時間とNPSを集約する。"""
    elapsed = sum(row['search_elapsed_ns'] for row in rows)
    histogram = Counter(row['completed_depth'] for row in rows)
    return {
        'moves': len(rows),
        'nodes': sum(row['nodes'] for row in rows),
        'leaves': sum(row['leaves'] for row in rows),
        'mean_search_s': elapsed / len(rows) / 1e9 if rows else None,
        'nps': sum(row['nodes'] for row in rows) / (elapsed / 1e9) if elapsed else None,
        'completed_depth': dict(histogram),
        'completion_rate': histogram[depth] / len(rows) if rows else None,
    }


@dataclass(frozen=True)
class _PairJob:
    """開発用先後ペアに渡す凍結済みの入力。"""

    runtime: Path
    model: Path
    opening: Path
    frozen: Path
    depth: int
    setup: _Setup
    config: dict[str, object]
    assets: dict[Path, str]


def _baseline_config(depth: int, setup: _Setup) -> dict[str, object]:
    """凍結対照の探索設定を直列と開発用取得で共用する。"""
    return {
        'format_version': 2,
        'budget': {'kind': 'time', 'limit_ns': setup['internal_limit_ns']},
        'search': {
            'max_depth': depth,
            'tt_capacity': 0,
            'board_backend': 'bitboard',
            'move_ordering': 'static',
            'manual_evaluation': 'manual-mobility',
        },
    }


def _read_pair_report(attempt: Path) -> _SourceReport:
    """保存された原評価を、既存の検証入口に渡す形で読む。"""
    return cast('_SourceReport', json.loads((attempt / 'report.json').read_bytes()))


def _validate_fixed_pair(
    report: _SourceReport, attempt: Path, job: _PairJob, elapsed: float
) -> dict[str, object]:
    """指定深度の全通常着手が記録され、対局が正常なことを確認する。"""
    summary = _pair_result(report, attempt, elapsed, job.depth, f'd{job.depth}', job.setup)
    if summary['status'] != 'valid' or elapsed > job.setup['max_pair_wall_s']:
        raise ValueError(f'fixed_pair_failed:{summary["blockers"]}')
    assessment = cast('Mapping[str, object]', report['statistics']['assessment'])
    if assessment.get('request_success') is not True:
        raise ValueError('pair_assessment_failed')
    for role in ('A', 'B'):
        planned = sum(
            command.get('phase') == 'normal_move'
            for game in report['games']
            for command in game['players'][role]['commands']
        )
        if len(cast(list[_SearchMeasure], summary[role])) != planned:
            raise ValueError('missing_fixed_depth_observation')
    if any(game['genmove_target_over'] for game in cast(list[dict[str, object]], summary['games'])):
        raise ValueError('fixed_pair_genmove_target_over')
    return summary


def _collect_fixed_pair(attempt: Path, job: _PairJob) -> dict[str, object]:
    """通常のハーネスで一組を取得し、原証拠と開発用集計を保存する。"""
    for asset, expected in job.assets.items():
        if _read_sha(asset) != expected:
            raise ValueError(f'pair_input_changed:{asset}')
    candidate = _candidate(job.runtime, job.model, job.depth, attempt)
    candidate_assets = (
        *sorted((job.runtime / 'reversi_player').glob('*.py')),
        job.runtime / 'reversi_player/response_config.json',
        job.model,
        candidate,
    )
    baseline_assets = (
        *sorted(job.frozen.parent.glob('*.py')),
        job.frozen.parent / 'response_config.json',
    )
    _write(
        attempt / 'input.json',
        {
            'assets': {str(p): _read_sha(p) for p in (*candidate_assets, *baseline_assets)},
            'opening': str(job.opening),
            'opening_sha256': job.assets[job.opening],
            'argv': sys.orig_argv,
            'qualification': 'descriptive',
        },
    )
    setup = job.setup
    start = perf_counter()
    report = evaluate.evaluate(
        candidate,
        job.frozen,
        games=2,
        seed=setup['eval_seed'],
        selection_seed=setup['selection_seed'],
        startup_timeout=setup['external_startup_s'],
        command_timeout=setup['routine_s'],
        genmove_timeout=setup['genmove_external_s'],
        openings_file=job.opening,
        assets_a=candidate_assets,
        assets_b=baseline_assets,
        config_b=job.config,
        evaluation_profile='descriptive',
        budget_policy='descriptive',
        evidence_dir=attempt / 'r',
    )
    with (attempt / 'report.json').open('x', encoding='utf-8') as stream:
        stream.write(
            json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n'
        )
    summary = _validate_fixed_pair(report, attempt, job, perf_counter() - start)
    _write(attempt / 'summary.json', summary)
    return summary


def _verify_fixed_pair(attempt: Path, job: _PairJob) -> dict[str, object]:
    """再開時にハッシュに加えて公開検証入口と固定深度の集計を照合する。"""
    report = _read_pair_report(attempt)
    inspection = contracts.inspect_evaluation(report)
    if (
        inspection['integrity_errors']
        or inspection['gameplay']['status'] != 'verified'
        or inspection['coverage']['status'] != 'verified'
    ):
        raise ValueError('pair_evidence_invalid')
    saved = json.loads((attempt / 'summary.json').read_bytes())
    summary = _validate_fixed_pair(report, attempt, job, float(saved['wall_s']))
    if summary != saved:
        raise ValueError('pair_summary_mismatch')
    return summary


def _play_development(
    root: Path,
    runtime: Path,
    models: Path,
    out: Path,
    registered: Path,
    depth: int,
    frozen: Path,
    setup: _Setup,
    workers: int,
    resume: bool,
) -> None:
    """個別の取得契約を保ったまま固定深度ペアを並列実行する。"""
    open_files = sorted((registered / 'fixed').glob('*.json'))
    if len(open_files) != setup['fixed_pairs']:
        raise ValueError('opening_registration_count_mismatch')
    cases = [openings.load_population(path)['entries'] for path in open_files]
    if any(len(entries) != 1 for entries in cases) or len(
        {entries[0]['case_id'] for entries in cases}
    ) != len(cases):
        raise ValueError('duplicate_or_invalid_pair_opening')
    models_for = {name: models / name / (name + '.r11') for name in ('nn', 'ridge')}
    common_paths = (
        *sorted((runtime / 'reversi_player').glob('*.py')),
        runtime / 'reversi_player/response_config.json',
        *sorted(frozen.parent.glob('*.py')),
        frozen.parent / 'response_config.json',
    )
    source_paths = (
        *sorted((root / 'harness').glob('*.py')),
        Path(__file__).resolve(),
        Path(development_pairs.__file__).resolve(),
        Path(phase7_longrun_os.__file__).resolve(),
    )
    hashes = {p: _read_sha(p) for p in (*common_paths, *open_files, *models_for.values())}
    config = _baseline_config(depth, setup)
    tasks = {
        f'{i + 1:02}-{name}': _PairJob(
            runtime,
            models_for[name],
            path,
            frozen,
            depth,
            setup,
            config,
            {p: hashes[p] for p in (*common_paths, models_for[name], path)},
        )
        for i, path in enumerate(open_files)
        for name in (('nn', 'ridge') if i % 2 == 0 else ('ridge', 'nn'))
    }

    def publish(results: list[dict[str, object]]) -> None:
        """全ペアの確認後に、予定順の集計を発行する。"""
        aggregate = {
            name: _summarize(
                [
                    record
                    for key, record in zip(tasks, results, strict=True)
                    if key.endswith('-' + name)
                ],
                setup['bootstrap_seed'],
                depth,
            )
            for name in models_for
        }
        final = out / 'aggregate.json'
        if final.exists() and json.loads(final.read_bytes()) == json.loads(json.dumps(aggregate)):
            return
        phase7_longrun_os.replace_json(final, aggregate)

    development_pairs.run_pairs(
        out,
        tasks,
        {
            'depth': depth,
            'setup': setup,
            'baseline_config': config,
            'runtime': evaluate._runtime_info(),
            'inputs': {str(p): digest for p, digest in hashes.items()},
            'harness': {str(p): _read_sha(p) for p in source_paths},
            'qualification': 'descriptive',
        },
        _collect_fixed_pair,
        _verify_fixed_pair,
        workers=workers,
        resume=resume,
        publish=publish,
    )


def _play(
    root: Path,
    models: Path,
    out: Path,
    registered: Path,
    depth: int,
    regime: str,
    frozen: Path,
    setup: _Setup,
) -> None:
    """既存ハーネスを用い、1序盤ずつ先後双方の原本を保存する。"""
    out.mkdir(parents=True)
    config = _baseline_config(depth, setup)
    _write(out / 'baseline-config.json', config)
    mode = 'time' if regime == 'time' else 'fixed'
    open_files = sorted((registered / mode).glob('*.json'))
    if len(open_files) != (setup['time_pairs'] if mode == 'time' else setup['fixed_pairs']):
        raise ValueError('opening_registration_count_mismatch')
    models_for = {name: models / name / (name + '.r11') for name in ('nn', 'ridge')}
    frozen_assets = tuple(sorted(frozen.parent.glob('*.py'))) + (
        frozen.parent / 'response_config.json',
    )
    research_assets = tuple(
        root / 'reversi_player' / name
        for name in (
            'reversi.py',
            'manual_evaluation.py',
            'bitboard.py',
            'ai_engine.py',
            'timed_search.py',
            'search_trace.py',
            'nn_evaluation.py',
            'response_config.json',
        )
    )
    aggregate: dict[str, list[dict[str, object]]] = {'nn': [], 'ridge': []}
    for i, opening in enumerate(open_files):
        order = ('nn', 'ridge') if i % 2 == 0 else ('ridge', 'nn')
        for name in order:
            pair = out / f'{i + 1:02}-{name}'
            pair.mkdir()
            candidate = _candidate(root, models_for[name], depth, pair)
            assets = (*research_assets, models_for[name], candidate)
            case = openings.load_population(opening)['entries'][0]
            _write(
                pair / 'input.json',
                {
                    'models': {str(p): _read_sha(p) for p in (*assets, *frozen_assets)},
                    'opening': str(opening),
                    'opening_sha256': _read_sha(opening),
                    'argv': sys.orig_argv,
                    'case_id': case['case_id'],
                    'research_settings': {
                        'max_depth': depth,
                        'limit_ns': setup['internal_limit_ns'],
                        'board': 'bitboard',
                        'order': 'static',
                        'tt': 0,
                    },
                    'qualification': 'descriptive',
                },
            )
            start = perf_counter()
            report = evaluate.evaluate(
                candidate,
                frozen,
                games=2,
                seed=setup['eval_seed'],
                selection_seed=setup['selection_seed'],
                startup_timeout=setup['external_startup_s'],
                command_timeout=setup['routine_s'],
                genmove_timeout=setup['genmove_external_s'],
                openings_file=opening,
                assets_a=assets,
                assets_b=frozen_assets,
                config_b=out / 'baseline-config.json',
                evaluation_profile='descriptive',
                budget_policy='descriptive',
                evidence_dir=pair / 'r',
            )
            _write(pair / 'report.json', report)
            elapsed = perf_counter() - start
            rec = _pair_result(report, pair, elapsed, depth, regime, setup)
            _write(pair / 'summary.json', rec)
            aggregate[name].append(rec)
            print(f'{regime} {i + 1}/{len(open_files)} {name}: {rec["status"]}', flush=True)
            if elapsed > setup['max_pair_wall_s']:
                raise TimeoutError('registered_pair_wall_limit')
    _write(
        out / 'aggregate.json',
        {
            name: _summarize(rows, setup['bootstrap_seed'], depth)
            for name, rows in aggregate.items()
        },
    )


def _baseline_search(game: _Game, evidence: Path) -> list[_SearchMeasure]:
    """凍結候補のtrace4原本から通常着手だけを抽出する。"""
    artifact = game['budget']['B'].get('artifact')
    if not isinstance(artifact, dict) or artifact.get('exists') is not True:
        return []
    name, digest = artifact.get('path'), artifact.get('sha256')
    if not isinstance(name, str) or not isinstance(digest, str):
        raise ValueError('invalid_frozen_trace_reference')
    path = evidence / name
    if _read_sha(path) != digest:
        raise ValueError('frozen_trace_hash_mismatch')
    records = []
    for line in path.read_bytes().splitlines():
        record = json.loads(line)
        if record['type'] == 'genmove' and record['phase'] == 'normal_move':
            records.append(cast(_SearchMeasure, record))
    return records


def _pair_result(
    report: _SourceReport, pair: Path, wall: float, depth: int, regime: str, setup: _Setup
) -> dict[str, object]:
    """原本から実測を抽出し、指定深度を完了したかを別の判定にする。"""
    games = report['games']
    arcs = {
        int(path.name.split('-')[2]): [json.loads(line) for line in path.read_bytes().splitlines()]
        for path in sorted(pair.glob('search-game-*.jsonl'))
    }
    results: list[dict[str, object]] = []
    a_search, b_search = [], []
    blockers = []
    for game in games:
        leg = game['leg']
        left = cast(list[_SearchMeasure], arcs.get(leg, []))
        right = _baseline_search(game, pair / 'r' / report['run_id'])
        a_search.extend(left)
        b_search.extend(right)
        white = game['colors']['W'] == 'A'
        board = game['final_board']
        color = 'W' if white else 'B'
        margin = (
            sum(row.count(color) - row.count('B' if white else 'W') for row in board)
            if board
            else None
        )
        seconds = {
            role: [
                float(c['seconds'])
                for c in game['players'][role]['commands']
                if c['command'].startswith('genmove ') and c['seconds'] is not None
            ]
            for role in ('A', 'B')
        }
        if game['error'] is not None or game['protocol_status'] != 'verified':
            blockers.append('protocol_or_game_failure')
        if not left or not right:
            blockers.append('missing_search_observation')
        if regime != 'time' and any(row['completed_depth'] != depth for row in left + right):
            blockers.append('fixed_depth_not_completed')
        results.append(
            {
                'score': game['score_a'],
                'margin': margin,
                'color': color,
                'genmove_seconds': seconds,
                'status': game['game_status'],
                'error': game['error'],
                'genmove_target_over': sum(
                    t > setup['genmove_target_s'] for values in seconds.values() for t in values
                ),
            }
        )
    if len(games) != 2:
        blockers.append('missing_color_pair')
    return {
        'games': results,
        'wall_s': wall,
        'status': 'valid' if not blockers else 'diagnostic',
        'blockers': blockers,
        'A': a_search,
        'B': b_search,
    }


def _summarize(rows: list[dict[str, object]], seed: int, depth: int) -> dict[str, object]:
    """全試行の異常と、成立した先後組の参考成績を併記する。"""
    played = [game for row in rows for game in cast(list[dict[str, object]], row['games'])]
    usable = [
        cast(list[dict[str, object]], row['games']) for row in rows if row['status'] == 'valid'
    ]
    valid = [game for group in usable for game in group]
    pair_scores = [mean([cast(float, g['score']) for g in group]) for group in usable]
    scores = Counter(cast(float, g['score']) for g in valid)
    search = {
        role: _search_summary(
            [data for row in rows for data in cast(list[_SearchMeasure], row[role])], depth
        )
        for role in ('A', 'B')
    }
    wall = [
        s for game in played for s in cast(dict[str, list[float]], game['genmove_seconds'])['A']
    ]
    return {
        'attempted_pairs': len(rows),
        'valid_pairs': len(usable),
        'games_observed': len(played),
        'wins': scores[1],
        'draws': scores[0.5],
        'losses': scores[0],
        'score': mean(pair_scores) if pair_scores else None,
        'paired_reference95': _interval(pair_scores, seed),
        'mean_margin': mean(cast(int, g['margin']) for g in valid) if valid else None,
        'score_by_color': {
            color: {
                str(k): v
                for k, v in Counter(g['score'] for g in valid if g['color'] == color).items()
            }
            for color in ('B', 'W')
        },
        'search': search,
        'genmove_p50': median(wall) if wall else None,
        'genmove_p95': sorted(wall)[(len(wall) * 95 + 99) // 100 - 1] if wall else None,
        'genmove_max': max(wall) if wall else None,
        'target_over': sum(cast(int, g['genmove_target_over']) for g in played),
        'blockers': Counter(reason for row in rows for reason in cast(list[str], row['blockers'])),
    }


def _probe_model(
    root: Path, model: Path, case: dict[str, object], path: Path, depth: int
) -> dict[str, object]:
    """代表局面を独立refereeで照合し、研究側の応答を取得する。"""
    path.mkdir(parents=True)
    script = _candidate(root, model, depth, path)
    rows = cast(list[str], case['rows'])
    color = cast(str, case['color'])
    history = cast(list[dict[str, object]], case['history'])
    with protocol.Player(script, startup_timeout=5, command_timeout=1, genmove_timeout=10) as child:
        for step in history:
            move = cast(list[int] | None, step['position'])
            if move is not None and child.command(f'play {step["color"]} {move[0]} {move[1]}') != [
                'OK'
            ]:
                raise ValueError('phase11_replay_failed')
        if child.command('showboard') != rows:
            raise ValueError('phase11_replay_mismatch')
        choices = referee.legal_moves(rows, color)
        response = child.command(f'genmove {color}')[0]
        seconds = child.commands[-1]['seconds']
        if choices:
            x, y = (int(value) for value in response.split())
            if (x, y) not in choices:
                raise ValueError('phase11_illegal_move')
            if child.command('showboard') != list(referee.apply_move(rows, color, (x, y))):
                raise ValueError('phase11_updated_board_mismatch')
        elif response != 'NG':
            raise ValueError('phase11_pass_or_terminal_reply')
        peak = phase9b_compare._peak_bytes(child.process.pid)
    _write(path / 'wire.json', child.evidence())
    (metrics,) = tuple(path.glob('search-direct-*.jsonl'))
    observed = _read_sha(metrics)
    records = [json.loads(line) for line in metrics.read_bytes().splitlines()]
    if len(records) != int(bool(choices)):
        raise ValueError('phase11_diagnostic_response_count_mismatch')
    return {
        'label': case['label'],
        'depth_cap': depth,
        'startup_seconds': child.startup_seconds,
        'peak_rss_bytes': peak,
        'seconds': seconds,
        'response': response,
        'ordinary_seconds': [
            event['seconds']
            for event in child.commands
            if not event['startup_probe'] and event['command'].split()[0] not in ('genmove', 'quit')
        ],
        'diagnostics': records,
        'diag_sha256': observed,
    }


def _benchmark(
    root: Path, models: Path, out: Path, positions: Path, frozen: Path, setup: _Setup
) -> None:
    """同じ代表局面をD3と時間上限D6で各評価器に実行する。"""
    out.mkdir(parents=True)
    cases = cast(list[dict[str, object]], json.loads(positions.read_bytes()))
    snapshots: dict[str, list[dict[str, object]]] = {name: [] for name in ('manual', 'nn', 'ridge')}
    phase9_before = phase9b_compare.SCRIPT
    phase9b_compare.SCRIPT = frozen
    try:
        for i, case in enumerate(cases):
            names = ('manual', 'nn', 'ridge')
            for depth in (3, 6):
                for name in names[i % 3 :] + names[: i % 3]:
                    folder = out / f'{i:02}-{depth}-{name}'
                    if name == 'manual':
                        config = {
                            'format_version': 2,
                            'budget': {'kind': 'time', 'limit_ns': setup['internal_limit_ns']},
                            'search': {
                                'max_depth': depth,
                                'tt_capacity': 0,
                                'board_backend': 'bitboard',
                                'move_ordering': 'static',
                                'manual_evaluation': 'manual-mobility',
                            },
                        }
                        row = phase9b_compare._sample(case, folder, config, depth)
                    else:
                        row = _probe_model(root, models / name / f'{name}.r11', case, folder, depth)
                    _write(folder / 'result.json', row)
                    snapshots[name].append(row)
    finally:
        phase9b_compare.SCRIPT = phase9_before
    _write(out / 'result.json', {'positions_sha256': _read_sha(positions), 'rows': snapshots})


def main() -> None:
    """登録・固定深度・時間対局を独立して実行する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=('register', 'bench', 'd1', 'd3', 'time'))
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--models', type=Path)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--positions', type=Path)
    parser.add_argument('--workers', type=int, help='D1/D3 development pair workers')
    parser.add_argument(
        '--resume', action='store_true', help='verify and reuse completed development pairs'
    )
    parser.add_argument(
        '--runtime-root', type=Path, help='frozen runtime root for development pairs'
    )
    args = parser.parse_args()
    if args.workers is not None and (args.stage not in ('d1', 'd3') or args.workers < 1):
        parser.error('--workers requires d1 or d3 and a positive value')
    if args.workers is None and (args.resume or args.runtime_root is not None):
        parser.error('--resume and --runtime-root require --workers')
    config = json.loads(args.config.read_bytes())
    settings = cast(_Setup, config['matches'])
    root = Path(__file__).resolve().parents[1]
    if args.stage == 'register':
        _register(root, args.data, args.out / 'openings', settings)
        return
    if args.models is None or args.baseline is None:
        parser.error('matches require models and frozen baseline')
    frozen = _freeze(args.baseline, config['fixed']['research_zip_sha256'], args.out / 'baseline')
    if args.stage == 'bench':
        if (
            args.positions is None
            or _read_sha(args.positions) != config['fixed']['representative_positions_sha256']
        ):
            parser.error('bench requires the registered positions')
        _benchmark(root, args.models, args.out / 'bench', args.positions, frozen, settings)
        return
    depth = {'d1': 1, 'd3': 3, 'time': 6}[args.stage]
    if args.workers is not None:
        _play_development(
            root,
            (args.runtime_root or root).resolve(),
            args.models.resolve(),
            (args.out / args.stage).resolve(),
            (args.out / 'openings').resolve(),
            depth,
            frozen.resolve(),
            settings,
            args.workers,
            args.resume,
        )
        return
    _play(
        root,
        args.models,
        (args.out / args.stage).resolve(),
        args.out / 'openings',
        depth,
        args.stage,
        frozen,
        settings,
    )


if __name__ == '__main__':
    main()
