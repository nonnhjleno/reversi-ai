"""Environment Calibrationのworkerが凍結ZIPだけをimportする条件を確認する。"""

from __future__ import annotations

from pathlib import Path
from zipfile import ZipFile

import pytest

from tools import environment_calibration_measure as calibration


def _write_worker_zip(path: Path) -> None:
    """worker実行に必要な最小moduleを合成ZIPへ書き込む。"""
    members = {
        'reversi.py': (
            "SOURCE = 'synthetic-frozen-zip'\n"
            'def legal_moves_for(rows, color):\n'
            '    return [(0, 0)]\n'
            'def apply_move(rows, color, move):\n'
            '    return rows\n'
        ),
        'timed_search.py': (
            'from types import SimpleNamespace\n'
            'import reversi\n'
            'class ResponsePolicy:\n'
            '    def __init__(self, max_depth):\n'
            '        self.max_depth = max_depth\n'
            'def search_iterative(*args, **kwargs):\n'
            "    if reversi.SOURCE != 'synthetic-frozen-zip':\n"
            "        raise RuntimeError('current_source_fallback')\n"
            '    return SimpleNamespace(move=(0, 0), value=0, completed_depth=4,\n'
            '        max_depth_started=4, nodes=1, leaves=1, cutoffs=0,\n'
            "        stop_reason='depth')\n"
        ),
        'search_trace.py': ('def direct_evaluator(*args, **kwargs):\n    return None\n'),
    }
    with ZipFile(path, 'w') as archive:
        for name, source in members.items():
            archive.writestr(name, source)


def test_fixed_worker_imports_only_from_synthetic_frozen_zip(tmp_path: Path) -> None:
    """凍結worker subprocessが合成ZIP内のmoduleで処理を完了する。"""
    archive = tmp_path / 'frozen-candidate.zip'
    _write_worker_zip(archive)
    entry = {'board': ['E' * 8 for _ in range(8)], 'to_move': 'B'}

    result = calibration._launch_fixed('F', archive, entry)

    assert result['candidate'] == 'F'
    assert result['completed_depth'] == 4
    assert result['worker_stderr'] == ''


def test_missing_frozen_zip_does_not_fall_back_to_current_source(tmp_path: Path) -> None:
    """ZIP欠損時は現行moduleへ代替せずworker失敗を伝える。"""
    entry = {'board': ['E' * 8 for _ in range(8)], 'to_move': 'B'}
    with pytest.raises(RuntimeError, match='frozen_candidate_archive_not_found'):
        calibration._launch_fixed('F', tmp_path / 'missing.zip', entry)


def test_extracted_directory_is_not_accepted_as_frozen_zip(tmp_path: Path) -> None:
    """展開済みdirectoryを凍結ZIPのimport rootと誤認しない。"""
    extracted = tmp_path / 'frozen_F'
    extracted.mkdir()
    with pytest.raises(ValueError, match='frozen_candidate_archive_must_be_zip'):
        calibration._frozen_modules(extracted)


def test_frozen_zip_missing_worker_module_is_rejected(tmp_path: Path) -> None:
    """ZIP直下に必要なworker moduleが無ければimport前に失敗する。"""
    archive = tmp_path / 'incomplete.zip'
    with ZipFile(archive, 'w') as output:
        output.writestr('reversi.py', 'SOURCE = "incomplete"\n')

    with pytest.raises(ImportError, match='frozen_candidate_worker_modules_missing'):
        calibration._frozen_modules(archive)
