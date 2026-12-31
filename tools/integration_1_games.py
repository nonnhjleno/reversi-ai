"""Integration-1 最終候補と凍結Candidate-Eの固定条件対局を実行する。

凍結ZIPの全メンバーをマニフェストと照合して証拠ディレクトリへ展開し、
通常プロトコル・固定開局・先後交換・ペア単位チェックポイントで対局する。
既存の `tools.eval_3_stage_d` の対局収集・検証・集計関数を再利用する。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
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

_CONFIG_PATH = common.ROOT / 'configs/integration_1/20261231-01.json'
_MANIFEST_PATH = common.ROOT / 'submissions/candidate-e/manifest.json'
_STAGE_ID = 'integration-1-20261231-01:games'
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


def _emit(root: Path, **state: object) -> None:
    common.emit(root, _STAGE_ID, **state)


def _sources() -> dict[str, str | None]:
    """対局で使うスコア・探索・ラッパー源のSHA-256を返す。"""
    return common.source_fingerprints(
        extra=(
            'tools/integration_1.py',
            'tools/integration_1_player.py',
            'tools/integration_1_games.py',
        )
    )


def _extract_frozen(root: Path, time_mode: str) -> Path:
    """凍結ZIPを照合し、全メンバーを固定ディレクトリへ展開する。"""
    config = _load_json(_CONFIG_PATH)
    manifest = _load_json(_MANIFEST_PATH)
    cond = _TIME_CONDITIONS[time_mode]
    package = str(cond['package'])
    zip_path = common.ROOT / 'submissions/candidate-e' / str(cond['zip_name'])
    expected_zip = {
        '65s': str(config['baseline']['candidate_e_65s_zip_sha256']),
        '90s': str(config['baseline']['candidate_e_90s_zip_sha256']),
    }[package]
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
    record = {
        'package': package,
        'zip_path': str(zip_path.relative_to(common.ROOT)),
        'zip_sha256': actual_zip,
        'extracted_dir': str(target.relative_to(root)),
        'members_sha256': extracted,
    }
    replace_json(root / f'games/frozen-{package}.json', record)
    return target


def _prepare_finalist_wrapper(root: Path, time_mode: str) -> Path:
    """最終候補の設定JSONと起動ラッパーを固定生成する。"""
    finalist = _load_json(root / 'finalist.json')
    config = {
        'candidate_id': str(finalist['candidate_id']),
        'tt': finalist['tt'],
        'ordering': str(finalist['ordering']),
        'time_mode': time_mode,
    }
    safe_time = time_mode.replace('.', '')
    config_path = root / f'games/wrappers/finalist_{safe_time}.json'
    config_path.parent.mkdir(parents=True, exist_ok=True)
    replace_json(config_path, config)
    wrapper = root / f'games/wrappers/finalist_{safe_time}.py'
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


def _run_condition(root: Path, time_mode: str, pair_count: int) -> None:
    """1時間条件の固定ペア対局をチェックポイント付きで実行し要約する。"""
    common.verify_fixed_assets()
    cond = _TIME_CONDITIONS[time_mode]
    frozen_dir = _extract_frozen(root, time_mode)
    script_a = _prepare_finalist_wrapper(root, time_mode)
    script_b = _prepare_frozen_wrapper(root, time_mode, frozen_dir)
    entries, selection_hash = _load_openings(pair_count)
    finalist = _load_json(root / 'finalist.json')
    sources = _sources()
    tag = str(cond['tag'])
    cond_name = f'finalist_vs_frozen__{tag}'
    matches_root = root / 'games/matches' / cond_name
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
            'cand_a': str(finalist['candidate_id']),
            'time_a': time_mode,
            'tt_a': finalist['tt'],
            'ordering_a': str(finalist['ordering']),
            'cand_b': 'frozen_candidate_e',
            'time_b': time_mode,
            'tt_b': 'off',
            'script_a': str(script_a),
            'script_b': str(script_b),
        }
    inputs = {
        'stage_id': _STAGE_ID,
        'condition': cond_name,
        'selection_hash': selection_hash,
        'openings_sha256': common.OPENINGS_SHA256,
        'pair_count': pair_count,
        'finalist': finalist,
        'frozen_zip_sha256': common.sha256_file(
            common.ROOT / 'submissions/candidate-e' / str(cond['zip_name'])
        ),
        'scripts': {
            'a': script_a.read_text(encoding='utf-8'),
            'b': script_b.read_text(encoding='utf-8'),
        },
        'sources': sources,
    }
    _emit(
        root,
        stage='condition_started',
        condition=cond_name,
        pair_count=pair_count,
        time_mode=time_mode,
        files_present=all(path.is_file() for path in (script_a, script_b)),
        sources=sources,
        **common.check_resources(root),
    )
    development_pairs.run_pairs(
        matches_root,
        tasks,
        inputs,
        stage_d._collect_pair,
        stage_d._verify_pair,
        workers=1,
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
            'time_mode': time_mode,
            'pair_count_requested': pair_count,
            'time_contract': cond,
            'finalist': finalist,
            'sources': sources,
            'environment': common.environment_sample(),
            'argv': list(sys.argv),
            'matched': summary,
            'completed_utc': datetime.now(timezone.utc).isoformat(),
        },
    )
    common.write_inventory(root)
    _emit(root, stage='condition_complete', condition=cond_name, **summary)


def _write_combined_summary(root: Path) -> None:
    summaries: dict[str, Any] = {}
    for time_mode, cond in _TIME_CONDITIONS.items():
        path = root / f'games/summary_{cond["tag"]}.json'
        if path.is_file():
            summaries[time_mode] = _load_json(path)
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
    parser.add_argument('action', choices=('run', 'summary'))
    parser.add_argument('directory', type=Path)
    parser.add_argument('time_mode', nargs='?', choices=tuple(_TIME_CONDITIONS))
    parser.add_argument('--pairs', type=int, default=20)
    args = parser.parse_args(argv)
    root = args.directory.resolve()
    if args.action == 'summary':
        _write_combined_summary(root)
        return
    if args.time_mode is None:
        raise SystemExit('time_mode is required')
    if not 1 <= args.pairs <= 20:
        raise SystemExit('pairs must be 1..20')
    _run_condition(root, args.time_mode, args.pairs)
    _write_combined_summary(root)


if __name__ == '__main__':
    main()
