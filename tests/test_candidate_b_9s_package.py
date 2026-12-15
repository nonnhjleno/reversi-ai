"""Candidate-B 9秒版の差分と時間期限を検証する。"""

import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / 'submissions/candidate-b'
BASE = FOLDER / 'ranger-candidate-b-manual-mt-20261215-655adc5.zip'
CANDIDATE = FOLDER / 'ranger-candidate-b-manual-mt-9s-20261216.zip'
MANIFEST = FOLDER / 'ranger-candidate-b-manual-mt-9s-20261216.manifest.json'


def test_candidate_b_9s_changes_only_registered_time_configuration():
    """提出済みZIPとの変更が時間上限と応答目標だけであることを確かめる。"""
    with zipfile.ZipFile(BASE) as old, zipfile.ZipFile(CANDIDATE) as new:
        assert new.testzip() is None
        assert set(old.namelist()) == set(new.namelist())
        assert len(new.namelist()) == 7
        changed = {name for name in new.namelist() if old.read(name) != new.read(name)}
        assert changed == {'response_config.json', 'timed_search.py'}
        assert old.read('timed_search.py').replace(
            b'MAX_TIME_BUDGET_NS = 6_500_000_000',
            b'MAX_TIME_BUDGET_NS = 9_473_684_210',
        ) == new.read('timed_search.py')
        old_config = json.loads(old.read('response_config.json'))
        new_config = json.loads(new.read('response_config.json'))
        assert old_config['target_ns'] == 7_000_000_000
        old_config['target_ns'] = 9_500_000_000
        assert old_config == new_config
        manifest = json.loads(MANIFEST.read_bytes())
        assert manifest['zip_sha256'] == hashlib.sha256(CANDIDATE.read_bytes()).hexdigest()
        assert manifest['members'] == {
            name: hashlib.sha256(new.read(name)).hexdigest() for name in new.namelist()
        }


def test_candidate_b_9s_deadline_keeps_existing_reserve_rules():
    """受付から9秒の停止期限と既存の安全余裕を別々に確認する。"""
    with zipfile.ZipFile(CANDIDATE) as archive:
        config = json.loads(archive.read('response_config.json'))
        source = archive.read('timed_search.py')
    limit = 9_473_684_210
    assert b'MAX_TIME_BUDGET_NS = 9_473_684_210' in source
    reserve = max(100_000, min(120_000_000, limit * 4 // 5), limit // 20)
    assert reserve == 473_684_210
    assert limit - reserve == 9_000_000_000
    assert config['target_ns'] - config['stop_margin_ns'] == 9_000_000_000
    assert config['new_depth_margin_ns'] == 1_000_000_000
    assert config['stop_margin_ns'] == 500_000_000
