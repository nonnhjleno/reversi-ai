"""Game Analysis 1のSGF正規化・取込・抽出・解析・比較の契約を検証する。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import zipfile

import pytest

from tests.test_ordering_1 import position
from tools import game_analysis as ga
from tools import game_analysis_analysis as analysis
from tools import game_analysis_compare as compare
from tools import game_analysis_sgf as sgf
from tools import game_analysis_store as store

SGF_294 = (
    b'(;FF[4]GM[2]CA[UTF-8]SZ[8]AP[ReversiArena]\n'
    b'PB[ranger (v1)]PW[level1 (v1)]DT[2026-12-18]RE[B+56]GC[game_id=294]\n'
    b'AB[ed][de]AW[dd][ee]\n'
    b';B[dc];W[cc];B[cd];W[ec];B[fd];W[be];B[cb];W[ca];B[fe];W[eb];B[db];W[ea];B[da];'
    b'W[fc];B[fa];W[gd];B[ba];W[cf];B[bc];W[ac];B[df];W[ff];B[fb];W[dg];B[bd];W[ad];'
    b'B[ce];W[bb];B[ef];W[bf];B[aa];W[fg];B[af];W[ae];B[ab];W[ga];B[ha];W[];B[ag];'
    b'W[bg];B[ah];W[bh];B[cg];W[eg];B[ch];W[];B[hd];W[hc];B[he];W[hf];B[ge];W[gc];'
    b'B[hb];W[];B[gf];W[];B[hg];W[];B[fh];W[gg];B[eh];W[gb];B[gh])'
)


def _entry(sgf_bytes: bytes = SGF_294) -> dict[str, object]:
    """正規化テスト用のmanifest entryを返す。"""
    return {
        'id': '294',
        'black': 'ranger (v1)',
        'white': 'level1 (v1)',
        'date': '2026-12-18',
        'result': 'B+56',
        'moves': 58,
        'passes': 5,
        'exclude_baseline_from_analysis': True,
        'filename': 'game-294.sgf',
        'state': 'downloaded',
        'bytes': len(sgf_bytes),
        'sha256': hashlib.sha256(sgf_bytes).hexdigest(),
        'player_names': ['ranger', 'level1'],
        'player_version_ids': ['6', '2'],
        'source_url': 'https://example.invalid/294.sgf',
    }


def _manifest(games: list[dict[str, object]]) -> dict[str, object]:
    """取込テスト用のmanifest文書を返す。"""
    return {
        'schema': 1,
        'version_id': '6',
        'origin': 'https://example.invalid',
        'started_at': '2026-12-18T19:21:14.997Z',
        'complete': True,
        'expected_game_count': len(games),
        'downloaded': len(games),
        'games': games,
        'skipped_unfinished': [],
        'errors': [],
    }


def _write_zip(
    path: Path,
    manifest: dict[str, object],
    members: dict[str, bytes],
) -> None:
    """manifestとSGFメンバーを持つZIPを書き出す。"""
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr(
            'manifest-version-6-test.json',
            json.dumps(manifest, ensure_ascii=False),
        )
        for name, data in members.items():
            archive.writestr(name, data)


def test_normalize_manifest_moves_excludes_passes():
    """manifestのmovesがパスを除く着手数である契約を検証する。"""
    record = sgf.normalize_game(
        SGF_294,
        _entry(),
        server_generation='version-6',
        zip_sha256='zip',
        zip_filename='test.zip',
        sgf_member='game-294.sgf',
        manifest_member='manifest-version-6-test.json',
        manifest_sha256='manifest',
    )
    assert record['move_count'] == 63
    assert record['pass_count'] == 5
    assert record['analysis_eligible'] is False
    assert record['exclusion_reasons'] == ['baseline_level_0_or_1']
    bad = _entry()
    bad['moves'] = 63
    with pytest.raises(sgf.SgfError, match='manifest_move_count_mismatch'):
        sgf.normalize_game(
            SGF_294,
            bad,
            server_generation='version-6',
            zip_sha256='zip',
            zip_filename='test.zip',
            sgf_member='game-294.sgf',
            manifest_member='manifest-version-6-test.json',
            manifest_sha256='manifest',
        )


def test_import_zip_is_idempotent_and_extracts_records(tmp_path):
    """ZIP取込・索引保存・正規化棋譜の読込と冪等性を検証する。"""
    zip_path = tmp_path / 'arena.zip'
    _write_zip(zip_path, _manifest([_entry()]), {'game-294.sgf': SGF_294})
    root = tmp_path / 'arena'
    first = ga.import_zip(zip_path, data_root=root)
    assert first['normalized_new'] == 1
    assert first['quarantined'] == 0
    assert first['reused'] is False
    assert (root / 'raw' / 'arena.zip').read_bytes() == zip_path.read_bytes()
    normalized = root / 'normalized' / 'version-6' / 'game-294.json'
    assert normalized.is_file()
    catalog = store.load_index(root, 'zips')
    assert len(catalog['zips']) == 1
    games = store.load_index(root, 'games')
    assert 'version-6/294' in games['games']
    second = ga.import_zip(zip_path, data_root=root)
    assert second['reused'] is True
    records = ga.load_normalized_records(root)
    assert len(records) == 1
    assert records[0][1]['game_id'] == '294'


def test_import_zip_quarantines_missing_member(tmp_path):
    """manifestにあるがZIPにないSGFを隔離し、正規化しない。"""
    zip_path = tmp_path / 'missing.zip'
    entry = _entry()
    entry['id'] = '999'
    entry['filename'] = 'game-999.sgf'
    _write_zip(zip_path, _manifest([entry]), {})
    root = tmp_path / 'arena'
    result = ga.import_zip(zip_path, data_root=root)
    assert result['normalized_new'] == 0
    assert result['quarantined'] == 1
    diagnostics = store.load_index(root, 'diagnostics')
    reasons = [item.get('reason') for item in diagnostics['diagnostics'] if isinstance(item, dict)]
    assert 'missing_sgf_member' in reasons
    assert list((root / 'quarantine' / 'version-6').glob('*.json'))


def test_extract_critical_scans_normalized_record(tmp_path):
    """正規化済み棋譜を再生し、除外と候補抽出の件数を検証する。"""
    zip_path = tmp_path / 'arena.zip'
    _write_zip(zip_path, _manifest([_entry()]), {'game-294.sgf': SGF_294})
    root = tmp_path / 'arena'
    ga.import_zip(zip_path, data_root=root)
    records = ga.load_normalized_records(root)
    all_games = analysis.extract_critical(records, only_eligible=False)
    assert all_games['games_scanned'] == 1
    assert all_games['positions_scanned'] == 63
    assert all_games['diagnostics'] == []
    eligible = analysis.extract_critical(records, only_eligible=True)
    assert eligible['games_scanned'] == 0
    assert eligible['skipped_excluded_games'] == 1


def test_analyze_positions_verifies_exact_endgame():
    """終盤局面で参照探索・独立oracle・仮説分類が揃うことを検証する。"""
    rows, color = position(901, 4)
    condition = analysis.reference_condition(
        2, exact_max_empties=6, exact_max_nodes=1_500_000, exact_max_seconds=5.0
    )
    payload = {
        'position_id': 'pos-test',
        'position_hash': 'hash-test',
        'symmetry_key': 'sym-test',
        'orbit_id': 'orbit-test',
        'game_key': 'version-6/1',
        'server_generation': 'version-6',
        'game_id': '1',
        'date': '2026-12-18',
        'ranger_color': 'B',
        'opponent': {'name': 'IK3'},
        'result': {'winner': 'B'},
        'analysis_eligible': True,
        'exclusion_reasons': [],
        'termination': {'kind': 'terminal'},
        'ply': 60,
        'board': list(rows),
        'turn': color,
        'played_move': None,
        'played_pass': True,
        'reasons': ['endgame_position'],
        'features': {},
    }
    result = analysis.analyze_positions([payload], condition)
    assert result['scheduled'] == 1
    assert result['completed'] == 1
    assert result['errors'] == []
    row = result['rows'][0]
    assert row['reference']['status'] == 'complete'
    assert row['exact']['status'] == 'verified'
    assert [item['category'] for item in row['hypotheses']] == ['A', 'B', 'C', 'D', 'E', 'F']
    assert result['summary']['exact_verified'] == 1


def test_regression_benchmark_dedup_and_verify():
    """対称重複を除いた開発用ベンチマークと改善・退行・時間違反判定を検証する。"""
    reference = {
        'status': 'complete',
        'values': {'0 0': 0.5, '0 1': -1.0, '1 1': 1.0},
        'best_moves': ['1 1'],
        'best_value': 1.0,
        'match': False,
        'regret': 0.5,
    }
    base = {
        'server_generation': 'version-6',
        'game_id': '1',
        'game_key': 'version-6/1',
        'symmetry_key': 'sym',
        'orbit_id': 'orbit',
        'position_id': 'p1',
        'position_hash': 'h1',
        'ply': 5,
        'board': list(position(901, 0)[0]),
        'turn': 'B',
        'played_move': [0, 0],
        'played_pass': False,
        'ranger_color': 'B',
        'opponent': {'name': 'IK3'},
        'result': {'winner': 'W'},
        'analysis_eligible': True,
        'exclusion_reasons': [],
        'termination': {'kind': 'terminal'},
        'reasons': ['large_regret'],
        'features': {},
        'reference': reference,
        'exact': {'status': 'not_applicable'},
    }
    duplicate = {**base, 'game_key': 'version-6/2', 'game_id': '2', 'ply': 6}
    benchmark = analysis.build_regression_benchmark(
        [base, duplicate],
        max_per_game=1,
        strong_opponents=['IK3'],
        source_description='test',
    )
    assert benchmark['count'] == 1
    assert benchmark['dataset_role'] == 'development_regression'
    assert benchmark['formal_independent_evaluation'] is False
    entry = benchmark['entries'][0]
    assert 'strong_opponent' in entry['labels']
    assert 'reference_mismatch' in entry['labels']
    candidate_results = [
        {
            'position_id': 'p1',
            'status': 'ok',
            'move': [1, 1],
            'completed_depth': 4,
            'elapsed_ns': 100,
        }
    ]
    verified = analysis.verify_benchmark(
        benchmark,
        candidate_results,
        candidate_name='candidate',
        budget={'kind': 'time', 'limit_ns': 1000, 'response_target_ns': 800},
        source_hashes={},
    )
    assert verified['regret_improved'] == 1
    assert verified['regressed'] == 0
    assert verified['evaluated_count'] == 1
    worsened = analysis.verify_benchmark(
        benchmark,
        [
            {
                'position_id': 'p1',
                'status': 'ok',
                'move': [0, 1],
                'completed_depth': 4,
                'elapsed_ns': 2000,
            }
        ],
        candidate_name='candidate',
        budget={'kind': 'time', 'limit_ns': 1000, 'response_target_ns': 800},
        source_hashes={},
    )
    assert worsened['regressed'] == 1
    assert len(worsened['time_safety']['violations']) == 1


def test_analyze_resume_rejects_changed_schedule(tmp_path):
    """再開時に解析対象の並びが変わっていたらidentity不一致で停止する。"""
    rows, color = position(901, 4)
    condition = analysis.reference_condition(2, exact_max_empties=6, exact_max_seconds=5.0)
    payload = {
        'position_id': 'pos-a',
        'position_hash': 'hash-a',
        'board': list(rows),
        'turn': color,
        'played_move': None,
        'game_key': 'version-6/1',
        'ply': 60,
        'features': {},
    }
    analysis.analyze_positions([payload], condition, output=tmp_path)
    other_rows, other_color = position(902, 4)
    changed = {
        **payload,
        'position_id': 'pos-b',
        'position_hash': 'hash-b',
        'board': list(other_rows),
        'turn': other_color,
    }
    with pytest.raises(ValueError, match='analysis_resume_identity_mismatch'):
        analysis.analyze_positions([changed], condition, output=tmp_path, resume=True)


def test_compare_rows_records_candidate_comparison_on_terminal_position():
    """合法手がない局面で候補比較と仮説更新を安全に記録する。"""
    rows, color = position(901, 0)
    payload = {
        'position_id': 'pos-terminal',
        'board': list(rows),
        'turn': color,
        'played_move': None,
        'reference': {'status': 'complete', 'best_moves': ['0 0'], 'regret': 0.5},
        'exact': {'status': 'not_applicable'},
        'features': {},
    }
    specs = [compare.candidate_spec('test', move_ordering='static')]
    result = compare.compare_rows([payload], specs, budget_seconds=0.5)
    assert result['count'] == 1
    comparisons = result['rows'][0]['comparisons']
    assert comparisons['test']['move'] is None
    assert comparisons['test']['stop_reason'] == 'no_legal_move'
    assert [item['category'] for item in result['rows'][0]['hypotheses']] == [
        'A',
        'B',
        'C',
        'D',
        'E',
        'F',
    ]
