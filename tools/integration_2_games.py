"""Integration-2 最終候補の開発対局を固定条件で実行する。

主比較は `integration2_best` 対 `integration1_best`、補助比較は
`integration2_best` 対凍結Candidate-Eを固定開局・先後交換・ペア単位
チェックポイントで実行する。既存の対局収集・検証・集計関数を再利用する。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import zipfile
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

from tools import development_pairs
from tools import eval_3_common as common
from tools import eval_3_stage_d as stage_d
from tools.experiment_environment import PowerPolicy
from tools.phase7_longrun_os import replace_json

_CONFIG_PATH = common.ROOT / 'configs/integration_2/20261231-01.json'
_MANIFEST_PATH = common.ROOT / 'submissions/candidate-e/manifest.json'
_STAGE_ID = 'integration-2-20261231-01:games'
_OPENING_SEED = 20261224
_TIME_CONDITIONS: dict[str, dict[str, Any]] = {
    '6.5s': {
        'tag': '65',
        'package': '65s',
        'zip_name': 'ranger-candidate-e-65s.zip',
        'target_seconds': 7.0,
        'external_seconds': 10.0,
    },
    '9.0s': {
        'tag': '90',
        'package': '90s',
        'zip_name': 'ranger-candidate-e-90s.zip',
        'target_seconds': 9.5,
        'external_seconds': 10.0,
    },
}


def _load_json(path: Path) -> dict[str, Any]:
    raw = json.loads(path.read_bytes())
    if not isinstance(raw, dict):
        raise ValueError(f'json_object_required: {path}')
    return cast(dict[str, Any], raw)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sources() -> dict[str, str | None]:
    """対局で使うソースのSHA-256を返す。"""
    return common.source_fingerprints(
        extra=(
            'tools/integration_2.py',
            'tools/integration_2_runtime.py',
            'tools/integration_2_player.py',
            'tools/integration_2_games.py',
            'reversi_player/endgame_solver.py',
        )
    )


def _extract_frozen(root: Path, time_mode: str) -> Path:
    """凍結Candidate-EのZIPをマニフェストと照合し固定ディレクトリへ展開する。"""
    config = _load_json(_CONFIG_PATH)
    manifest = _load_json(_MANIFEST_PATH)
    cond = _TIME_CONDITIONS[time_mode]
    package = str(cond['package'])
    zip_path = common.ROOT / 'submissions/candidate-e' / str(cond['zip_name'])
    frozen = cast(dict[str, Any], config['baseline']['frozen_candidate_e'])
    expected_zip = str(
        frozen['candidate_e_65s_zip_sha256']
        if package == '65s'
        else frozen['candidate_e_90s_zip_sha256']
    )
    actual_zip = common.sha256_file(zip_path)
    if actual_zip != expected_zip:
        raise ValueError(f'candidate_e_zip_sha256_mismatch: {actual_zip}')
    members = cast(dict[str, str], manifest['packages'][package]['members_sha256'])
    target = root / 'games/frozen' / package
    target.mkdir(parents=True, exist_ok=True)
    extracted: dict[str, str] = {}
    with zipfile.ZipFile(zip_path) as archive:
        names = set(archive.namelist())
        if names != set(members):
            raise ValueError('candidate_e_zip_members_mismatch')
        for name in sorted(names):
            data = archive.read(name)
            digest = _sha256_bytes(data)
            if digest != members[name]:
                raise ValueError(f'candidate_e_member_sha256_mismatch: {name}')
            path = target / name
            if path.is_file():
                if common.sha256_file(path) != digest:
                    raise ValueError(f'frozen_extract_mismatch: {name}')
            else:
                path.write_bytes(data)
            extracted[name] = digest
    replace_json(
        root / f'games/frozen-{package}.json',
        {
            'package': package,
            'zip_path': str(zip_path.relative_to(common.ROOT)),
            'zip_sha256': actual_zip,
            'extracted_dir': str(target.relative_to(root)),
            'members_sha256': extracted,
        },
    )
    return target


def _finalist_config(finalist: dict[str, Any], time_mode: str) -> dict[str, Any]:
    """finalist.jsonから対局設定を作る。"""
    config: dict[str, Any] = {
        'candidate': finalist['candidate'],
        'tt': finalist['tt'],
        'ordering': str(finalist['ordering']),
        'time_mode': time_mode,
    }
    if isinstance(finalist.get('endgame'), dict):
        config['endgame'] = finalist['endgame']
    if isinstance(finalist.get('allocation'), dict):
        config['allocation'] = finalist['allocation']
    return config


def _integration1_opponent(finalist: dict[str, Any]) -> dict[str, Any]:
    """主比較の対戦相手 integration1_best の設定を返す。"""
    raw = finalist.get('opponent_integration1')
    if isinstance(raw, dict):
        return {
            'candidate_id': str(raw['candidate_id']),
            'tt': raw['tt'],
            'ordering': str(raw['ordering']),
        }
    baseline = _load_json(
        common.ROOT / 'evaluation_results/integration-1/20261231-01/finalist.json'
    )
    return {
        'candidate_id': str(baseline['candidate_id']),
        'tt': baseline['tt'],
        'ordering': str(baseline['ordering']),
    }


def _prepare_finalist_wrapper(root: Path, finalist: dict[str, Any], time_mode: str) -> Path:
    """Integration-2最終候補の設定JSONと起動ラッパーを固定生成する。"""
    config = _finalist_config(finalist, time_mode)
    safe_time = time_mode.replace('.', '')
    config_path = root / f'games/wrappers/finalist_{safe_time}.json'
    config_path.parent.mkdir(parents=True, exist_ok=True)
    replace_json(config_path, config)
    wrapper = root / f'games/wrappers/finalist_{safe_time}.py'
    content = (
        'from __future__ import annotations\n'
        'import sys\n'
        f'sys.path.insert(0, {str(common.ROOT)!r})\n'
        'from tools.integration_2_player import run_player\n\n'
        "if __name__ == '__main__':\n"
        f'    run_player({str(config_path)!r})\n'
    )
    if wrapper.is_file():
        if wrapper.read_text(encoding='utf-8') != content:
            raise ValueError(f'wrapper_tampered: {wrapper.name}')
    else:
        wrapper.write_text(content, encoding='utf-8')
    return wrapper


def _prepare_opponent_wrapper(root: Path, finalist: dict[str, Any], time_mode: str) -> Path:
    """integration1_best相当の対戦相手ラッパーを固定生成する。"""
    opponent = _integration1_opponent(finalist)
    config = {**opponent, 'time_mode': time_mode}
    safe_time = time_mode.replace('.', '')
    config_path = root / f'games/wrappers/opponent_integration1_{safe_time}.json'
    config_path.parent.mkdir(parents=True, exist_ok=True)
    replace_json(config_path, config)
    wrapper = root / f'games/wrappers/opponent_integration1_{safe_time}.py'
    content = (
        'from __future__ import annotations\n'
        'import sys\n'
        f'sys.path.insert(0, {str(common.ROOT)!r})\n'
        'from tools.integration_1_player import run_player\n\n'
        "if __name__ == '__main__':\n"
        f'    run_player({str(config_path)!r})\n'
    )
    if wrapper.is_file():
        if wrapper.read_text(encoding='utf-8') != content:
            raise ValueError(f'wrapper_tampered: {wrapper.name}')
    else:
        wrapper.write_text(content, encoding='utf-8')
    return wrapper


def _prepare_frozen_wrapper(root: Path, time_mode: str, frozen_dir: Path) -> Path:
    """凍結Candidate-Eを平坦展開ディレクトリから起動するラッパーを返す。"""
    safe_time = time_mode.replace('.', '')
    wrapper = root / f'games/wrappers/frozen_{safe_time}.py'
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    content = (
        'from __future__ import annotations\n'
        'import json\n'
        'import os\n'
        'import runpy\n'
        'import sys\n'
        'from pathlib import Path\n'
        f'sys.path.insert(0, {str(common.ROOT)!r})\n'
        'from tools import eval_3_common as common\n\n'
        'def _main() -> None:\n'
        f'    frozen = Path({str(frozen_dir)!r})\n'
        '    sys.path.insert(0, str(frozen))\n'
        '    try:\n'
        '        runpy.run_path(str(frozen / "candidate_e.py"), run_name="__main__")\n'
        '    finally:\n'
        '        peak_path = os.environ.get("EVAL3_PEAK_PATH")\n'
        '        if peak_path:\n'
        '            target = Path(peak_path)\n'
        '            target.parent.mkdir(parents=True, exist_ok=True)\n'
        '            target.write_text(\n'
        '                json.dumps({"peak_working_set_bytes": common.peak_working_set_bytes(),\n'
        '                            "pid": os.getpid()}),\n'
        '                encoding="utf-8",\n'
        '            )\n\n'
        "if __name__ == '__main__':\n"
        '    _main()\n'
    )
    if wrapper.is_file():
        if wrapper.read_text(encoding='utf-8') != content:
            raise ValueError(f'wrapper_tampered: {wrapper.name}')
    else:
        wrapper.write_text(content, encoding='utf-8')
    return wrapper


def _load_openings(pair_count: int) -> tuple[list[tuple[int, dict[str, Any]]], str]:
    if common.sha256_file(common.OPENINGS_PATH) != common.OPENINGS_SHA256:
        raise ValueError('development_openings_sha256_mismatch')
    from harness import openings

    pop = openings.load_population(common.OPENINGS_PATH)
    selected, manifest = openings.select_entries(pop, 20, _OPENING_SEED)
    entries = [dict(entry) for entry in selected][:pair_count]
    if len(entries) != pair_count:
        raise ValueError('development_openings_too_few')
    indexed = [(index, entry) for index, entry in enumerate(entries)]
    return indexed, str(manifest['selection_hash'])


def _collect_pair_staggered(attempt: Path, task: dict[str, Any]) -> dict[str, Any]:
    """既存収集の前にペアごとの起動待ちを入れ、同時起動の集中を避ける。

    対局・探索・外部期限の条件は変えず、独立プロセス起動が5秒の起動期限を
    超えるほど同時に集中するのを防ぐ。
    """
    delay = float(task.get('startup_stagger_seconds', 0.0))
    if delay > 0.0:
        time.sleep(delay)
    return stage_d._collect_pair(attempt, task)


def _run_condition(root: Path, mode: str, time_mode: str, pair_count: int) -> None:
    """1モード・1時間条件の固定ペア対局を実行して要約する。"""
    common.verify_fixed_assets()
    finalist = _load_json(root / 'finalist.json')
    cond = _TIME_CONDITIONS[time_mode]
    tag = f'{mode}_{cond["tag"]}'
    script_a = _prepare_finalist_wrapper(root, finalist, time_mode)
    if mode == 'main':
        script_b = _prepare_opponent_wrapper(root, finalist, time_mode)
        opponent_label = 'integration1_best'
        opponent_meta: dict[str, Any] = _integration1_opponent(finalist)
    elif mode == 'aux':
        frozen_dir = _extract_frozen(root, time_mode)
        script_b = _prepare_frozen_wrapper(root, time_mode, frozen_dir)
        opponent_label = 'frozen_candidate_e'
        opponent_meta = {
            'zip_sha256': common.sha256_file(
                common.ROOT / 'submissions/candidate-e' / str(cond['zip_name'])
            )
        }
    else:
        raise ValueError(f'unknown_game_mode: {mode}')
    entries, selection_hash = _load_openings(pair_count)
    sources = _sources()
    cond_name = f'{mode}__{tag}'
    matches_root = root / 'games/matches' / cond_name
    amendment = _load_json(common.ROOT / 'configs/integration_2/20270101-stage-g-amendment.json')
    if amendment['original_config_sha256'] != common.sha256_file(_CONFIG_PATH):
        raise ValueError('stage_g_original_config_sha256_mismatch')
    workers = int(amendment['workers'])
    if workers < 1:
        raise ValueError('workers_must_be_positive')
    tasks: dict[str, dict[str, Any]] = {}
    for index, case in entries:
        key = f'{index:02d}-p{index:02d}'
        tasks[key] = {
            'root': str(matches_root),
            'stage_id': _STAGE_ID,
            'condition': cond_name,
            'pair_index': index,
            'pair_id': key,
            'case': case,
            'cand_a': 'integration2_best',
            'time_a': time_mode,
            'script_a': str(script_a),
            'script_b': str(script_b),
            'startup_stagger_seconds': 3.0 + (index % workers) * 0.75,
        }
    inputs = {
        'stage_id': _STAGE_ID,
        'mode': mode,
        'condition': cond_name,
        'selection_hash': selection_hash,
        'openings_sha256': common.OPENINGS_SHA256,
        'pair_count': pair_count,
        'stage_g_amendment': amendment,
        'finalist': finalist,
        'opponent': opponent_label,
        'opponent_meta': opponent_meta,
        'scripts': {
            'a': script_a.read_text(encoding='utf-8'),
            'b': script_b.read_text(encoding='utf-8'),
        },
        'sources': sources,
    }
    development_pairs.run_pairs(
        matches_root,
        tasks,
        inputs,
        _collect_pair_staggered,
        stage_d._verify_pair,
        workers=workers,
        resume=matches_root.is_dir(),
        environment=PowerPolicy(battery_stop_percent=20, require_ac=True),
    )
    summary = stage_d._analyze_condition(
        matches_root,
        float(cond['target_seconds']),
        float(cond['external_seconds']),
    )
    replace_json(
        root / f'games/summary_{tag}.json',
        {
            'condition': cond_name,
            'mode': mode,
            'opponent': opponent_label,
            'time_mode': time_mode,
            'pair_count_requested': pair_count,
            'time_contract': cond,
            'finalist': finalist,
            'opponent_meta': opponent_meta,
            'sources': sources,
            'environment': common.environment_sample(),
            'argv': list(sys.argv),
            'matched': summary,
            'completed_utc': datetime.now(timezone.utc).isoformat(),
        },
    )
    common.write_inventory(root)


def _write_combined_summary(root: Path) -> None:
    summaries: dict[str, Any] = {}
    for mode in ('main', 'aux'):
        for cond in _TIME_CONDITIONS.values():
            path = root / f'games/summary_{mode}_{cond["tag"]}.json'
            if path.is_file():
                summaries[f'{mode}_{cond["tag"]}'] = _load_json(path)
    replace_json(
        root / 'games_summary.json',
        {
            'stage_id': _STAGE_ID,
            'summaries': summaries,
            'completed_utc': datetime.now(timezone.utc).isoformat(),
        },
    )
    common.write_inventory(root)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('main', 'aux', 'summary'))
    parser.add_argument('directory', type=Path)
    parser.add_argument('time_mode', nargs='?', choices=tuple(_TIME_CONDITIONS))
    parser.add_argument('--pairs', type=int, default=0)
    args = parser.parse_args(argv)
    root = args.directory.resolve()
    if args.mode == 'summary':
        _write_combined_summary(root)
        return
    if args.time_mode is None:
        raise SystemExit('time_mode is required')
    default_pairs = 20 if args.mode == 'main' else 8
    pairs = args.pairs or default_pairs
    if not 1 <= pairs <= 20:
        raise SystemExit('pairs must be 1..20')
    _run_condition(root, args.mode, args.time_mode, pairs)
    _write_combined_summary(root)


if __name__ == '__main__':
    main()
