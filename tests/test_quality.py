"""品質ゲートの失敗伝播とモデル漏れ検出。改変はpytestの一時領域だけに行う。"""

import ast
import csv
import hashlib
import json
import locale
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from xml.etree import ElementTree

import pytest

from tools import quality
from tools import evidence
from tools.evidence_plugin import record_expectation, record_observation

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('missing', range(9))
def test_scope_batch_requires_every_independent_diagnostic(missing):
    """他の8件がnonzeroを作っても、1対象の検査漏れを成功にしない。"""
    expected = {(f'probe_{index}.py', 3, 'no-untyped-def') for index in range(9)}
    lines = [
        f'probe_{index}.py:3: error: Function is missing a type annotation  [no-untyped-def]'
        for index in range(9)
    ]
    complete = subprocess.CompletedProcess([], 1, '\n'.join(lines), '')
    _assert_scope_diagnostics(complete, expected, ROOT)
    lines.pop(missing)
    incomplete = subprocess.CompletedProcess([], 1, '\n'.join(lines), '')
    with pytest.raises(AssertionError):
        _assert_scope_diagnostics(incomplete, expected, ROOT)


@pytest.mark.parametrize(
    'mutation', ['code', 'line', 'path', 'duplicate', 'extra', 'exit', 'stderr']
)
def test_scope_batch_rejects_non_equivalent_diagnostics(mutation):
    """終了値だけの成功判定へ戻ることや、誤った診断を黙って無視することを防ぐ。"""
    line = 'probe.py:3: error: Function is missing a type annotation  [no-untyped-def]'
    changed = {
        'code': line.replace('no-untyped-def', 'syntax'),
        'line': line.replace(':3:', ':4:'),
        'path': line.replace('probe.py', 'other.py'),
        'duplicate': line + '\n' + line,
        'extra': line + '\nother.py:1: error: bad  [syntax]',
        'exit': line,
        'stderr': line,
    }[mutation]
    result = subprocess.CompletedProcess(
        [], 2 if mutation == 'exit' else 1, changed, 'abnormal' if mutation == 'stderr' else ''
    )
    with pytest.raises(AssertionError):
        _assert_scope_diagnostics(result, {('probe.py', 3, 'no-untyped-def')}, ROOT)


def _model_copy(root: Path) -> None:
    """モデル検査に必要な原ファイルを新規一時領域へ複製する。原証拠は変更しない。"""
    shutil.copytree(
        ROOT / 'harness', root / 'harness', ignore=shutil.ignore_patterns('__pycache__')
    )
    (root / 'docs').mkdir()
    shutil.copy2(ROOT / 'docs/harness_architecture.md', root / 'docs/harness_architecture.md')
    shutil.copy2(ROOT / 'docs/harness_contracts.md', root / 'docs/harness_contracts.md')
    (root / 'tests/fixtures').mkdir(parents=True)
    shutil.copy2(ROOT / 'tests/fixtures/budget_player.py', root / 'tests/fixtures/budget_player.py')
    for directory in ('tools', 'reversi_player'):
        shutil.copytree(
            ROOT / directory, root / directory, ignore=shutil.ignore_patterns('__pycache__')
        )
    shutil.copy2(ROOT / 'pyproject.toml', root / 'pyproject.toml')


def _fake_result(step: quality.Step, log: Path, code: int) -> quality.StepResult:
    """集約の単体試験用に既知の終了値を作る。実コマンド検証は別の試験で行う。"""
    log.write_text(f'exit={code}\n', encoding='utf-8')
    if step.name in ('pytest', 'smoke'):
        directory = log.parent / step.name
        nodeid = 'tests/test_simulated.py::test_command'
        payloads = [
            {'kind': 'session_start'},
            {'kind': 'selected', 'nodeids': [nodeid]},
            {'kind': 'test_start', 'nodeid': nodeid},
        ]
        payloads.extend(
            {
                'kind': 'phase',
                'nodeid': nodeid,
                'when': when,
                'outcome': 'failed' if code and when == 'call' else 'passed',
                'duration': 0.0,
            }
            for when in ('setup', 'call', 'teardown')
        )
        payloads.extend(
            [
                {'kind': 'test_finish', 'nodeid': nodeid},
                {'kind': 'session_finish', 'exit_code': code, 'capture_errors': []},
            ]
        )
        events = [
            {
                **item,
                'format_version': 1,
                'sequence': index,
                'run_id': log.parent.name,
                'step': step.name,
            }
            for index, item in enumerate(payloads)
        ]
        (directory / 'events.jsonl').write_text(
            '\n'.join(json.dumps(event) for event in events) + '\n', encoding='utf-8'
        )
        failure = '<failure message="simulated" />' if code else ''
        (directory / (step.name + '.xml')).write_text(
            '<testsuites><testsuite tests="1"><testcase classname="tests.test_simulated" name="test_command" time="0">'
            + failure
            + '</testcase></testsuite></testsuites>',
            encoding='utf-8',
        )
    return {
        'name': step.name,
        'command': list(step.command),
        'exit_code': code,
        'seconds': 0.0,
        'log': log.name,
        'error': None,
        'passed': code == 0,
    }


def test_research_full_is_an_additional_explicit_quality_scope(tmp_path: Path) -> None:
    """通常FullだけではResearch Fullを満たさず、対象testと資産を登録から選ぶ。"""
    report_dir = tmp_path / 'evaluation_results' / 'quality-full-only'
    report_dir.mkdir(parents=True)
    (report_dir / 'quality.json').write_text(
        json.dumps(
            {
                'report_kind': 'quality_gate',
                'format_version': 1,
                'passed': True,
                'scope': 'full',
            }
        ),
        encoding='utf-8',
    )
    with pytest.raises(ValueError, match='research-full quality evidence is required'):
        quality.verify_quality_report(
            report_dir,
            tmp_path,
            required_scope='research-full',
            research_group='research-candidate-b',
        )

    output = tmp_path / 'quality-output'
    steps = quality.required_steps(ROOT, output, research_group='research-candidate-b')
    asset_step = next(step for step in steps if step.name == 'research_assets')
    research_tests_step = next(step for step in steps if step.name == 'research_pytest')
    suite = quality._research_scope_plan(ROOT, 'research-candidate-b')
    expected_ids = [item['test_id'] for item in suite['tests']]

    assert asset_step.command[asset_step.command.index('--suite') + 1] == ('research-candidate-b')
    assert [
        argument
        for argument in research_tests_step.command
        if argument.startswith('research_tests/')
    ] == expected_ids
    assert suite['group'] == 'research-candidate-b'
    assert {item['asset_id'] for item in suite['assets']} == {
        'phase10b-frozen-candidate',
        'candidate-a2-runtime-entrypoint',
        'candidate-b-held-out-population',
        'candidate-b-smoke-population',
    }


def test_research_tests_are_linted_and_fingerprinted_without_expanding_strict_scope() -> None:
    """research_testsをテストコードとして分類し、lint/hash対象から外さない。"""
    research_test = ROOT / 'research_tests/test_historical_assets.py'
    inventory = {path.relative_to(ROOT).as_posix() for path in quality.python_inventory(ROOT)}
    hashes = quality._source_hashes(ROOT)

    assert research_test.is_file()
    assert 'research_tests/test_historical_assets.py' not in inventory
    assert 'research_tests/test_historical_assets.py' in hashes
    assert quality.validate_scope(ROOT) == []


def test_documentation_file_links_resolve():
    """現行資料と履歴のローカルリンク先を検査する。外部URLや見出しの存在は検査しない。"""
    documents = [ROOT / 'README.md', ROOT / 'AGENTS.md', *sorted((ROOT / 'docs').rglob('*.md'))]
    missing = []
    for document in documents:
        links = re.findall(r'!?\[[^\]\n]*\]\(([^)\n]+)\)', document.read_text(encoding='utf-8'))
        for target in links:
            if target.startswith('#') or re.match(r'[a-zA-Z][a-zA-Z0-9+.-]*:', target):
                continue
            path = target.split('#', 1)[0]
            if path and not (document.parent / path).exists():
                missing.append(f'{document.relative_to(ROOT).as_posix()}: {target}')
    assert missing == []


def test_source_hashes_use_relocated_specification(tmp_path):
    """旧パスの同名ファイルではなく、移動した仕様のbytesと新パスを記録する。"""
    (tmp_path / 'docs').mkdir()
    specification = tmp_path / 'docs/プログラム開発方法.md'
    specification.write_text('仕様の正本。\n', encoding='utf-8')
    (tmp_path / 'プログラム開発方法.md').write_text('旧配置の別内容。\n', encoding='utf-8')
    hashes = quality._source_hashes(tmp_path)
    assert hashes == {
        'docs/プログラム開発方法.md': hashlib.sha256(specification.read_bytes()).hexdigest()
    }


@pytest.mark.parametrize('mutation', ['unchanged', 'changed', 'deleted'])
def test_gate_tracks_relocated_specification_in_snapshots_and_manifest(tmp_path, mutation):
    """新配置の仕様変更・欠損を旧パスの囮で隠せず、正常系は保存まで成功する。"""
    root = tmp_path / 'source'
    _model_copy(root)
    shutil.copy2(ROOT / 'requirements-dev.txt', root / 'requirements-dev.txt')
    specification = root / 'docs/プログラム開発方法.md'
    specification.write_text('仕様の正本。\n', encoding='utf-8')
    initial_hash = hashlib.sha256(specification.read_bytes()).hexdigest()
    (root / 'プログラム開発方法.md').write_text('旧配置の別内容。\n', encoding='utf-8')

    def runner(step, source, log):
        """検査途中の仕様だけを一時領域で変更し、各コマンド自体は成功させる。"""
        if step.name == 'lint':
            if mutation == 'changed':
                specification.write_text('検査中に変更された仕様。\n', encoding='utf-8')
            elif mutation == 'deleted':
                specification.unlink()
        return _fake_result(step, log, 0)

    output = tmp_path / 'run'
    report = quality.run_gate(root, output, runner)
    key = 'docs/プログラム開発方法.md'
    assert report['source_hashes'][key] == initial_hash
    assert 'プログラム開発方法.md' not in report['source_hashes']
    assert report['passed'] is (mutation == 'unchanged')
    snapshot = next(item for item in report['steps'] if item['name'] == 'snapshot')
    assert snapshot['passed'] is (mutation == 'unchanged')
    if mutation == 'deleted':
        assert key not in report['source_hashes_end']
    else:
        assert (
            report['source_hashes_end'][key]
            == hashlib.sha256(specification.read_bytes()).hexdigest()
        )
    saved = json.loads((output / 'evidence.json').read_text(encoding='utf-8'))
    assert saved['manifest']['source_hashes'][key] == initial_hash
    assert saved['manifest']['model_contract_hashes'][key] == initial_hash
    assert evidence.verify_publication(output) == []


def test_model_matches_current_imports_and_formal_entry_edges():
    assert quality.validate_model(ROOT) == []


@pytest.mark.parametrize(
    'mutation', ['missing_edge', 'extra_edge', 'new_module', 'cycle', 'bypass']
)
def test_model_detects_import_and_formal_entry_contract_drift(tmp_path, mutation):
    """図だけ/実装だけを変更した場合に、過不足・循環・共通入口の迂回を検出する。"""
    _model_copy(tmp_path)
    document = tmp_path / 'docs/harness_architecture.md'
    if mutation == 'missing_edge':
        document.write_text(
            document.read_text(encoding='utf-8').replace('  A --> C\n', ''), encoding='utf-8'
        )
    elif mutation == 'extra_edge':
        document.write_text(
            document.read_text(encoding='utf-8').replace(
                'flowchart LR\n', 'flowchart LR\n  P --> A\n', 1
            ),
            encoding='utf-8',
        )
    elif mutation == 'new_module':
        (tmp_path / 'harness/unmodeled.py').write_text(
            '"""モデル未記載の試験module。"""\n', encoding='utf-8'
        )
    elif mutation == 'cycle':
        path = tmp_path / 'harness/referee.py'
        path.write_text(
            path.read_text(encoding='utf-8') + '\nfrom harness import evaluate\n', encoding='utf-8'
        )
    else:
        path = tmp_path / 'harness/analysis.py'
        path.write_text(
            path.read_text(encoding='utf-8').replace(
                'contracts.inspect_evaluation(', 'unvalidated_source('
            ),
            encoding='utf-8',
        )
    assert quality.validate_model(tmp_path)


@pytest.mark.parametrize(
    'failing_name', ['dependencies', 'lint', 'format', 'typing', 'pytest', 'smoke']
)
def test_gate_propagates_each_required_nonzero_and_keeps_other_results(tmp_path, failing_name):
    """各必須検査の単独失敗でも、他の成功結果や参考集計でgateを成功にしない。"""
    called = []

    def runner(step, root, log):
        """一種類だけnonzeroを返し、検査順と失敗後の実行継続を記録する。"""
        called.append(step.name)
        return _fake_result(step, log, 7 if step.name == failing_name else 0)

    report = quality.run_gate(ROOT, tmp_path / 'run', runner)
    assert not report['passed']
    assert report['model_errors'] == []
    assert called == ['dependencies', 'lint', 'format', 'typing', 'pytest', 'smoke']
    assert [item['name'] for item in report['steps']] == report['planned_steps']
    assert next(item for item in report['steps'] if item['name'] == failing_name)['exit_code'] == 7
    assert (tmp_path / 'run/quality.json').is_file()


def test_gate_environment_unavailable_is_not_executed_or_successful(tmp_path, monkeypatch):
    monkeypatch.setattr(quality, '_environment_errors', lambda root: ['clock runtime未対応'])

    def forbidden_runner(step, root, log):
        """対応環境を失った場合は外部検査を開始しないことを確認する。"""
        raise AssertionError('外部検査が実行された')

    report = quality.run_gate(ROOT, tmp_path / 'run', forbidden_runner)
    assert not report['passed']
    assert all(
        item['exit_code'] is None and item['seconds'] is None and not item['passed']
        for item in report['steps']
        if item['name'] in {'dependencies', 'lint', 'format', 'typing', 'pytest', 'smoke'}
    )


def test_scope_failure_cannot_be_covered_by_successful_commands(tmp_path, monkeypatch):
    """全外部検査と証拠収集が成功でも、必須scope失敗をFull成功へ昇格しない。"""
    monkeypatch.setattr(quality, 'validate_scope', lambda root: ['未登録の本番module'])

    def runner(step, root, log):
        """整合する成功journal/JUnitを返し、scope以外の失敗で隠さない。"""
        return _fake_result(step, log, 0)

    output = tmp_path / 'run'
    report = quality.run_gate(ROOT, output, runner)
    assert not report['passed']
    assert {step['name'] for step in report['steps'] if not step['passed']} == {
        'typing_scope',
        'snapshot',
    }
    assert evidence.verify_publication(output) == []


def test_gate_missing_model_cannot_be_covered_by_successful_commands(tmp_path, monkeypatch):
    def missing_model(root):
        """モデル読込不能は既知の過不足とは別の理由でgateを失敗にする。"""
        raise FileNotFoundError('missing model')

    def runner(step, root, log):
        """全コマンド成功だけではモデル未確認を補えない。"""
        return _fake_result(step, log, 0)

    monkeypatch.setattr(quality, 'validate_model', missing_model)
    report = quality.run_gate(ROOT, tmp_path / 'run', runner)
    assert not report['passed']
    assert report['model_errors']


@pytest.mark.parametrize('mutation', ['unpinned', 'undeclared', 'version', 'missing'])
def test_environment_detects_missing_or_changed_development_contract(
    tmp_path, monkeypatch, mutation
):
    """依存不在・宣言欠損・非固定版・版違いは対応環境として認可しない。"""
    source = (ROOT / 'requirements-dev.txt').read_text(encoding='utf-8')
    if mutation == 'unpinned':
        source = source.replace('ruff==0.17.0', 'ruff>=0.17.0')
    elif mutation == 'undeclared':
        source = source.replace('ruff==0.17.0\n', '')
    elif mutation == 'version':
        source = source.replace('ruff==0.17.0', 'ruff==0.0.0')
    else:

        def missing_package(name):
            """環境に必要toolがない場合のmetadata診断を再現する。"""
            raise quality.metadata.PackageNotFoundError(name)

        monkeypatch.setattr(quality.metadata, 'version', missing_package)
    (tmp_path / 'requirements-dev.txt').write_text(source, encoding='utf-8')
    assert quality._environment_errors(tmp_path)


def test_gate_positive_aggregation_and_existing_output_protection(tmp_path):
    def runner(step, root, log):
        """集約正常系。実際の全mandatoryコマンドはCLI検証で別途実行する。"""
        return _fake_result(step, log, 0)

    output = tmp_path / 'run'
    report = quality.run_gate(ROOT, output, runner)
    assert report['passed']
    before = (output / 'quality.json').read_bytes()
    with pytest.raises(FileExistsError):
        quality.run_gate(ROOT, output, runner)
    assert (output / 'quality.json').read_bytes() == before
    from harness import analysis

    assert analysis.assess_evaluation(report)['formal_eligibility'] == 'ineligible'


def test_gate_detects_source_changes_between_required_checks(tmp_path):
    """model検査後に追加した未検証moduleを、終了hashの更新だけで成功にしない。"""
    root = tmp_path / 'source'
    _model_copy(root)
    shutil.copy2(ROOT / 'requirements-dev.txt', root / 'requirements-dev.txt')

    def runner(step, source, log):
        """コマンド成功を返すが検査中のsource変更を明示的に注入する。"""
        if step.name == 'lint':
            (source / 'harness/changed.py').write_text('"""未検証の変更。"""\n', encoding='utf-8')
        return _fake_result(step, log, 0)

    report = quality.run_gate(root, tmp_path / 'run', runner)
    assert report['model_errors'] == []
    assert not report['passed']
    assert report['source_hashes'] != report['source_hashes_end']
    snapshot = next(item for item in report['steps'] if item['name'] == 'snapshot')
    assert not snapshot['passed']


@pytest.mark.parametrize('kind', ['nonzero', 'missing', 'timeout'])
def test_run_step_rejects_real_nonzero_unavailable_and_timeout(tmp_path, kind):
    """単体検査のmockに加えて、実OSプロセスの終了/不在/timeoutを検証する。"""
    command = (sys.executable, '-B', '-c', 'raise SystemExit(7)')
    timeout = 5.0
    if kind == 'missing':
        command = (str(tmp_path / 'does-not-exist.exe'),)
    elif kind == 'timeout':
        command = (sys.executable, '-B', '-c', 'import time; time.sleep(20)')
        timeout = 0.2
    result = quality.run_step(quality.Step(kind, command, timeout), tmp_path, tmp_path / 'step.txt')
    assert not result['passed']
    if kind == 'nonzero':
        assert result['exit_code'] == 7
    else:
        assert result['exit_code'] is None
        assert result['error']


def _decode_windows_cli_output(raw: bytes) -> str:
    """Windows外部コマンド出力をUTF-8およびCP932等の環境コードページで復号する。"""
    candidates = ['utf-8', 'cp932']
    if os.name == 'nt':
        candidates.append('mbcs')
    preferred = locale.getpreferredencoding(False)
    if preferred not in candidates:
        candidates.append(preferred)
    for encoding in candidates:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise UnicodeDecodeError(
        'utf-8', raw, 0, len(raw), 'unable to decode Windows CLI output with known encodings'
    )


def _assert_pid_not_in_tasklist(pid: str, run_fn=subprocess.run) -> None:
    """tasklistをバイト列で取得して復号し、指定PIDが存在しないことを検証する。"""
    listing = run_fn(
        ['tasklist', '/FI', f'PID eq {pid}', '/FO', 'CSV', '/NH'],
        capture_output=True,
        timeout=10,
        check=True,
    )
    output = _decode_windows_cli_output(listing.stdout)
    assert all(len(row) < 2 or row[1] != pid for row in csv.reader(output.splitlines()))


def test_decode_windows_cli_output_handles_cp932_and_utf8(monkeypatch):
    """PYTHONUTF8環境下でも日本語Windowsのtasklist(CP932)出力を誤復号せず検査できる。"""
    monkeypatch.setenv('PYTHONUTF8', '1')
    cp932_absent = '情報: 指定された条件に一致するタスクは実行されていません。\r\n'.encode('cp932')
    assert cp932_absent.startswith(b'\x8f')
    decoded_absent = _decode_windows_cli_output(cp932_absent)
    assert '情報:' in decoded_absent
    assert '情報:' in _decode_windows_cli_output(decoded_absent.encode('utf-8'))

    _assert_pid_not_in_tasklist(
        '9999',
        run_fn=lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, cp932_absent, b''),
    )
    cp932_alive = '"python.exe","4242","Console","1","12,345 K"\r\n'.encode('cp932')
    with pytest.raises(AssertionError):
        _assert_pid_not_in_tasklist(
            '4242',
            run_fn=lambda *args, **kwargs: subprocess.CompletedProcess(
                args[0], 0, cp932_alive, b''
            ),
        )


def test_timeout_stops_owned_child_process_tree(tmp_path):
    """Windowsで孫プロセスを残さず停止する。AIやユーザーの既存processは対象外。"""
    program = (
        'import subprocess, sys, time; '
        'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"]); '
        'print(child.pid, flush=True); time.sleep(20)'
    )
    log = tmp_path / 'tree.txt'
    result = quality.run_step(
        quality.Step('tree', (sys.executable, '-B', '-c', program), 1.0), tmp_path, log
    )
    assert not result['passed'] and 'timeout' in result['error']
    child_pid = log.read_text(encoding='utf-8').splitlines()[0]
    _assert_pid_not_in_tasklist(child_pid)


def test_taskkill_unavailable_still_collects_direct_child_and_reports_failure(
    tmp_path, monkeypatch
):
    """tree回収toolがない場合も直接子を待ち続けず、未確認の回収を成功にしない。"""
    original_run = subprocess.run

    def without_taskkill(command, *arguments, **keywords):
        """taskkillだけを不在にし、PID確認のtasklistは実際に実行する。"""
        if command[0] == 'taskkill':
            raise FileNotFoundError('taskkill unavailable')
        return original_run(command, *arguments, **keywords)

    monkeypatch.setattr(quality.subprocess, 'run', without_taskkill)
    log = tmp_path / 'missing-taskkill.txt'
    program = 'import os, time; print(os.getpid(), flush=True); time.sleep(20)'
    result = quality.run_step(
        quality.Step('missing-taskkill', (sys.executable, '-B', '-c', program), 1.0), tmp_path, log
    )
    assert not result['passed'] and 'taskkill unavailable' in result['error']
    child_pid = log.read_text(encoding='utf-8').splitlines()[0]
    _assert_pid_not_in_tasklist(child_pid, run_fn=original_run)


def test_gate_main_propagates_output_failure(monkeypatch, tmp_path):
    def fail_output(root, output, *, research_group=None):
        """保存不能を注入し、必須検査が成功したという仮定でもCLI0を返さない。"""
        raise PermissionError('output denied')

    monkeypatch.setattr(quality, 'ROOT', tmp_path)
    monkeypatch.setattr(quality, 'run_gate', fail_output)
    assert quality.main([]) == 1


def test_real_quality_cli_rejects_intentional_lint_type_and_test_failures(tmp_path):
    """一時repoの壊れたコードで実CLIを呼び、個々のnonzeroと総合終了1を確認する。"""
    _model_copy(tmp_path)
    (tmp_path / 'tools').mkdir(exist_ok=True)
    shutil.copy2(ROOT / 'tools/quality.py', tmp_path / 'tools/quality.py')
    shutil.copy2(ROOT / 'tools/__init__.py', tmp_path / 'tools/__init__.py')
    shutil.copy2(ROOT / 'tools/evidence.py', tmp_path / 'tools/evidence.py')
    shutil.copy2(ROOT / 'tools/evidence_plugin.py', tmp_path / 'tools/evidence_plugin.py')
    shutil.copy2(ROOT / 'requirements-dev.txt', tmp_path / 'requirements-dev.txt')
    (tmp_path / 'pyproject.toml').write_text(
        '[tool.ruff]\ninclude=["broken.py"]\n[tool.mypy]\nstrict=true\nfiles=["broken.py"]\n',
        encoding='utf-8',
    )
    (tmp_path / 'broken.py').write_text(
        'def broken()->str:\n return 3\nprint(undefined_name)\n', encoding='utf-8'
    )
    (tmp_path / 'pytest.ini').write_text(
        '[pytest]\ntestpaths=tests\nmarkers=\n smoke: negative\n', encoding='utf-8'
    )
    (tmp_path / 'tests/test_bad.py').write_text(
        'import pytest\n@pytest.mark.smoke\ndef test_bad():\n assert False\n', encoding='utf-8'
    )
    process = subprocess.run(
        [sys.executable, '-B', 'tools/quality.py'],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding='utf-8',
        timeout=90,
    )
    assert process.returncode == 1, process.stdout + process.stderr
    path = next((tmp_path / 'evaluation_results').glob('quality-*/quality.json'))
    report = json.loads(path.read_text(encoding='utf-8'))
    assert not report['passed'] and report['model_errors'] == []
    for name in ('lint', 'format', 'typing', 'pytest', 'smoke'):
        item = next(item for item in report['steps'] if item['name'] == name)
        assert not item['passed'] and item['exit_code'] != 0


def _sample_evidence(tmp_path, program, name='pytest', timeout=20.0):
    """一時pytestを実OSプロセスで実行し、標準JUnitと同じrunのjournalを得る。"""
    project = tmp_path / ('project-' + name)
    project.mkdir()
    (project / 'test_sample.py').write_text(program, encoding='utf-8')
    output = tmp_path / 'bundle'
    output.mkdir(exist_ok=True)
    directory = output / name
    directory.mkdir()
    command = (
        sys.executable,
        '-B',
        '-m',
        'pytest',
        '-q',
        '-p',
        'no:cacheprovider',
        '--tb=short',
        '-p',
        'tools.evidence_plugin',
        '--junitxml=' + str(directory / (name + '.xml')),
        '--verification-evidence-dir=' + str(directory),
        '--verification-run-id=bundle',
        '--verification-step=' + name,
    )
    original = os.environ.get('PYTHONPATH')
    os.environ['PYTHONPATH'] = str(ROOT)
    try:
        result = quality.run_step(
            quality.Step(name, command, timeout), project, output / (name + '.txt')
        )
    finally:
        if original is None:
            os.environ.pop('PYTHONPATH', None)
        else:
            os.environ['PYTHONPATH'] = original
    return output, result


@pytest.mark.parametrize(
    'program,expected,exit_code',
    [
        ('def test_pass():\n assert 1 == 1\n', 'passed', 0),
        ('def test_fail():\n assert 1 == 2\n', 'failed', 1),
        (
            'import pytest\ndef test_skip():\n pytest.skip("not available")\ndef test_pass():\n assert True\n',
            'skipped',
            0,
        ),
        (
            'import pytest\n@pytest.fixture\ndef broken():\n raise RuntimeError("setup")\ndef test_setup(broken):\n assert True\n',
            'error',
            1,
        ),
        (
            'import pytest\n@pytest.fixture\ndef skipped():\n pytest.skip("setup")\ndef test_setup(skipped):\n assert True\ndef test_pass():\n assert True\n',
            'skipped',
            0,
        ),
        (
            'import pytest\n@pytest.fixture\ndef broken():\n yield\n raise RuntimeError("teardown")\ndef test_teardown(broken):\n assert True\n',
            'error',
            1,
        ),
        (
            'import pytest\n@pytest.fixture\ndef broken():\n yield\n raise RuntimeError("teardown")\ndef test_both(broken):\n assert False\n',
            'error',
            1,
        ),
    ],
)
def test_evidence_matches_real_pytest_phases_and_junit(tmp_path, program, expected, exit_code):
    """call成功後のteardown失敗と負例を含み、元pytest結果と証拠の完全性を分離する。"""
    output, result = _sample_evidence(tmp_path, program)
    record = evidence.collect_step(output, 'bundle', {**result})
    assert result['exit_code'] == exit_code
    assert record['collection_status'] == 'complete', record['errors']
    assert record['tests'][0]['outcome'] == expected


@pytest.mark.parametrize(
    'program,exit_code,outcome',
    [
        ('raise RuntimeError("collection")\n', 2, 'failed'),
        ('import pytest\npytest.skip("module", allow_module_level=True)\n', 5, 'skipped'),
    ],
)
def test_evidence_collection_failure_is_not_a_passing_test(tmp_path, program, exit_code, outcome):
    """収集前の例外/skipも整合した証拠として保持し、正常callを補造しない。"""
    output, result = _sample_evidence(tmp_path, program)
    record = evidence.collect_step(output, 'bundle', {**result})
    assert result['exit_code'] == exit_code
    assert record['collection_status'] == 'complete', record['errors']
    assert record['tests'] == []
    assert record['collection'][0]['outcome'] == outcome


@pytest.mark.parametrize('kind', ['crash', 'timeout'])
def test_evidence_abrupt_pytest_preserves_partial_journal_and_log(tmp_path, kind):
    """強制終了でJUnit/session終了が欠けても開始済み情報を保持し、完成とは呼ばない。"""
    program = (
        'import os\ndef test_crash():\n os._exit(7)\n'
        if kind == 'crash'
        else 'import time\ndef test_slow():\n time.sleep(20)\n'
    )
    output, result = _sample_evidence(tmp_path, program, timeout=2.0)
    record = evidence.collect_step(output, 'bundle', {**result})
    assert not result['passed']
    assert record['collection_status'] == 'incomplete'
    assert (output / 'pytest.txt').is_file()
    assert record['errors']


@pytest.mark.parametrize(
    'mutation',
    [
        'missing_xml',
        'broken_xml',
        'wrong_count',
        'wrong_outcome',
        'missing_journal',
        'broken_journal',
        'wrong_run',
        'wrong_sequence',
    ],
)
def test_evidence_missing_or_mismatched_reports_never_become_complete(tmp_path, mutation):
    """新しい正常成果物への改変で欠損・破損・集計・実行対応の不一致を検出する。"""
    output, result = _sample_evidence(tmp_path, 'def test_pass():\n assert True\n')
    xml = output / 'pytest/pytest.xml'
    journal = output / 'pytest/events.jsonl'
    if mutation == 'missing_xml':
        xml.unlink()
    elif mutation == 'broken_xml':
        xml.write_text('<testsuites>', encoding='utf-8')
    elif mutation == 'wrong_count':
        xml.write_text(
            xml.read_text(encoding='utf-8').replace('tests="1"', 'tests="2"'), encoding='utf-8'
        )
    elif mutation == 'wrong_outcome':
        document = ElementTree.fromstring(xml.read_bytes())
        case = next(document.iter('testcase'))
        ElementTree.SubElement(case, 'failure').text = 'fake'
        xml.write_bytes(ElementTree.tostring(document, encoding='utf-8'))
    elif mutation == 'missing_journal':
        journal.unlink()
    elif mutation == 'broken_journal':
        journal.write_text('{', encoding='utf-8')
    else:
        events = [json.loads(line) for line in journal.read_text(encoding='utf-8').splitlines()]
        events[0]['run_id' if mutation == 'wrong_run' else 'sequence'] = 'other'
        journal.write_text(
            '\n'.join(json.dumps(event) for event in events) + '\n', encoding='utf-8'
        )
    assert evidence.collect_step(output, 'bundle', {**result})['collection_status'] == 'incomplete'


def test_evidence_same_nodeid_in_different_steps_has_distinct_execution_ids(tmp_path):
    """full/smokeで同じnodeidを使っても実行対応を上書きしない。"""
    records = []
    for name in ('pytest', 'smoke'):
        output, result = _sample_evidence(tmp_path, 'def test_pass():\n assert True\n', name=name)
        records.append(evidence.collect_step(output, 'bundle', {**result}))
    assert records[0]['tests'][0]['test_id'] == records[1]['tests'][0]['test_id']
    assert records[0]['tests'][0]['execution_id'] != records[1]['tests'][0]['execution_id']


@pytest.mark.parametrize('target', ['evidence.json', 'evidence.md'])
def test_evidence_save_failure_changes_gate_not_original_test_results(
    tmp_path, monkeypatch, target
):
    """必須派生保存の障害を注入し、旧成功結果を残したままgateだけを失敗にする。"""
    original = evidence.save_new

    def denied(path, text):
        """指定した派生証拠だけを保存不能にする。qualityの失敗記録は許可する。"""
        if path.name == target:
            raise PermissionError('injected evidence failure')
        original(path, text)

    def runner(step, root, log):
        """旧必須検査と対応JUnit/journalの成功を模擬する。"""
        return _fake_result(step, log, 0)

    monkeypatch.setattr(evidence, 'save_new', denied)
    report = quality.run_gate(ROOT, tmp_path / 'run', runner)
    assert not report['passed']
    assert all(item['passed'] for item in report['steps'] if item['name'] != 'evidence')
    assert not report['steps'][-1]['passed']
    assert (tmp_path / 'run/quality.json').is_file()
    assert evidence.verify_publication(tmp_path / 'run')


def test_evidence_publication_hashes_and_json_markdown_agree(tmp_path):
    """最後のquality markerと派生・元step bytesが一致する正常保存を確認する。"""

    def runner(step, root, log):
        """集約正常系の既知結果を返す。"""
        return _fake_result(step, log, 0)

    output = tmp_path / 'run'
    report = quality.run_gate(ROOT, output, runner)
    assert report['passed']
    assert evidence.verify_publication(output) == []
    bundle = json.loads((output / 'evidence.json').read_text(encoding='utf-8'))
    markdown = (output / 'evidence.md').read_text(encoding='utf-8')
    assert bundle['manifest']['run_id'] == 'run'
    assert 'test_command' in markdown
    assert bundle['validation_passed']
    assert len(bundle['manifest']['steps']) == 11
    assert len(bundle['manifest']['checks']) == 10
    before = (output / 'evidence.json').read_bytes()
    with pytest.raises(FileExistsError):
        evidence.save_new(output / 'evidence.json', 'changed')
    assert (output / 'evidence.json').read_bytes() == before
    (output / 'pytest/pytest.xml').write_text('changed', encoding='utf-8')
    assert 'step_artifact_hash_mismatch' in evidence.verify_publication(output)
    (output / 'typing.txt').write_text('changed', encoding='utf-8')
    assert 'check_log_hash_mismatch' in evidence.verify_publication(output)


def test_evidence_junit_preexisting_output_is_not_overwritten(tmp_path):
    """標準JUnitのwモードを使う前に、既存ファイルを検知して子を起動しない。"""
    path = tmp_path / 'pytest.xml'
    path.write_text('protected', encoding='utf-8')
    step = quality.Step(
        'pytest', (sys.executable, '-c', 'raise SystemExit(0)', '--junitxml=' + str(path))
    )
    result = quality.run_step(step, tmp_path, tmp_path / 'step.txt')
    assert not result['passed'] and result['exit_code'] is None
    assert path.read_text(encoding='utf-8') == 'protected'


@pytest.mark.parametrize('mutation', ['normal', 'hash', 'run'])
def test_evidence_explicit_expectation_and_original_artifact_correspondence(tmp_path, mutation):
    """期待・観測を明示登録し、原checkpointを変更せずrun/hash対応を照合する。"""
    source = tmp_path / 'source'
    source.mkdir()
    checkpoint = source / 'run-state.json'
    checkpoint.write_text(
        json.dumps({'run_id': 'other' if mutation == 'run' else 'source-run', 'schema_version': 5}),
        encoding='utf-8',
    )
    program = (
        'from tools.evidence_plugin import record_expectation, record_observation, record_harness_artifacts\n'
        'def test_record():\n'
        ' record_expectation("check", inputs=[1], expected=2, expectation_kind="fixed", model="model", contract="contract", implementation="implementation")\n'
        ' actual = 1 + 1\n'
        ' record_observation("check", actual)\n'
        ' assert actual == 2\n'
        f' record_harness_artifacts({{"run_id":"source-run","schema_version":5,"evidence":{{"root":{str(source)!r}}}}})\n'
    )
    output, result = _sample_evidence(tmp_path, program)
    if mutation == 'hash':
        checkpoint.write_text('changed', encoding='utf-8')
    record = evidence.collect_step(output, 'bundle', {**result})
    assert result['passed']
    assert record['tests'][0]['checks'][0]['expected'] == 2
    assert record['tests'][0]['observations'][0]['actual'] == 2
    assert record['collection_status'] == ('complete' if mutation == 'normal' else 'incomplete'), (
        record['errors']
    )


def test_evidence_secret_metadata_failure_does_not_modify_pytest_pass(tmp_path):
    """明示metadataの秘密キー拒否は証拠失敗とし、元assertの成功を変更しない。"""
    program = 'from tools.evidence_plugin import record_observation\ndef test_pass():\n record_observation("x", {"api_key":"do-not-save"})\n assert True\n'
    output, result = _sample_evidence(tmp_path, program)
    record = evidence.collect_step(output, 'bundle', {**result})
    assert result['passed']
    assert record['collection_status'] == 'incomplete'
    assert 'do-not-save' not in (output / 'pytest/events.jsonl').read_text(encoding='utf-8')


@pytest.mark.parametrize(
    'program,reason',
    [
        (
            'def test_all_eight_directions_flip_together():\n assert True\n',
            'important_evidence_missing',
        ),
        (
            'from tools.evidence_plugin import record_observation\ndef test_pass():\n record_observation("missing", 2)\n assert True\n',
            'observation_before_expectation',
        ),
        (
            'import pytest\ndef test_skip():\n pytest.skip("only skipped")\n',
            'successful_execution_not_demonstrated',
        ),
        (
            'import os\ndef test_pass():\n os.fsync = lambda descriptor: (_ for _ in ()).throw(OSError("fsync denied"))\n assert True\n',
            'plugin_save_error_in_log',
        ),
    ],
)
def test_evidence_missing_explicit_or_final_save_evidence_cannot_certify_pass(
    tmp_path, program, reason
):
    """元pytestの終了0でも、期待/観測や最終保存の不足はgate用証拠へ昇格しない。"""
    output, result = _sample_evidence(tmp_path, program)
    record = evidence.collect_step(output, 'bundle', {**result})
    assert result['passed']
    assert record['collection_status'] == 'incomplete'
    assert any(reason in error for error in record['errors'])


def test_evidence_missing_junit_with_success_exit_fails_public_gate(tmp_path):
    """終了0だけを返す公開runnerでも、必須JUnit不足をquality.jsonの失敗へ伝播する。"""

    def runner(step, root, log):
        """一つの生成済みJUnitを失わせ、旧検査の成功値はそのまま返す。"""
        result = _fake_result(step, log, 0)
        if step.name == 'pytest':
            (log.parent / 'pytest/pytest.xml').unlink()
        return result

    report = quality.run_gate(ROOT, tmp_path / 'run', runner)
    assert all(item['passed'] for item in report['steps'] if item['name'] != 'evidence')
    assert not report['passed']
    stored = json.loads((tmp_path / 'run/quality.json').read_text(encoding='utf-8'))
    assert not stored['passed']
    assert stored['steps'][-1]['name'] == 'evidence'


def test_evidence_final_quality_save_failure_leaves_partial_not_publication(tmp_path, monkeypatch):
    """派生JSONが書けても、最後のquality markerが書けない場合は完成としない。"""
    original = evidence.save_new

    def denied(path, text):
        """最後のpublicationだけを失敗させ、取得済み派生証拠を保護する。"""
        if path.name == 'quality.json':
            raise PermissionError('publication denied')
        original(path, text)

    def runner(step, root, log):
        """正常な旧検査と証拠を生成する。"""
        return _fake_result(step, log, 0)

    monkeypatch.setattr(evidence, 'save_new', denied)
    with pytest.raises(PermissionError):
        quality.run_gate(ROOT, tmp_path / 'run', runner)
    assert (tmp_path / 'run/evidence.json').is_file()
    assert not (tmp_path / 'run/quality.json').exists()
    assert evidence.verify_publication(tmp_path / 'run')


@pytest.mark.parametrize('name', ['quality.json', 'evidence.json', 'evidence.md'])
def test_evidence_fsync_failure_never_publishes_complete_filename(tmp_path, monkeypatch, name):
    """完成bytesを書いた後のfsync失敗でも、完成名のファイルが残る反例を防ぐ。"""

    def denied(descriptor):
        """書込後の実fsync呼出だけを失敗させる。"""
        raise OSError('fsync denied')

    monkeypatch.setattr(evidence.os, 'fsync', denied)
    target = tmp_path / name
    with pytest.raises(OSError, match='fsync denied'):
        evidence.save_new(target, '{"passed":true}\n')
    assert not target.exists()


def test_evidence_link_failure_does_not_publish_or_replace(tmp_path, monkeypatch):
    """排他公開が使えない保存先では、非排他的replaceにfallbackしない。"""

    def denied(source, target):
        """hardlink公開だけを保存不能にする。"""
        raise OSError('hardlink unavailable')

    monkeypatch.setattr(evidence.os, 'link', denied)
    target = tmp_path / 'evidence.json'
    with pytest.raises(OSError, match='hardlink unavailable'):
        evidence.save_new(target, 'new')
    assert not target.exists()


def test_evidence_publication_race_preserves_winner(tmp_path, monkeypatch):
    """preflight後に現れたwinnerを、pending公開時にも上書きしない。"""
    original = evidence.os.link

    def race(source, target):
        """公開直前に別writerの完成ファイルを作る。"""
        Path(target).write_text('winner', encoding='utf-8')
        original(source, target)

    monkeypatch.setattr(evidence.os, 'link', race)
    target = tmp_path / 'quality.json'
    with pytest.raises(FileExistsError):
        evidence.save_new(target, 'new')
    assert target.read_text(encoding='utf-8') == 'winner'


def test_evidence_pending_of_another_writer_is_protected(tmp_path):
    """新規作成に失敗したpendingをowned扱いで削除しない。"""
    target = tmp_path / 'evidence.json'
    pending = target.with_name(target.name + '.pending')
    pending.write_text('protected', encoding='utf-8')
    with pytest.raises(FileExistsError):
        evidence.save_new(target, 'new')
    assert pending.read_text(encoding='utf-8') == 'protected'
    assert not target.exists()


def test_evidence_real_fsync_failure_at_public_cli_cannot_leave_positive_marker(
    tmp_path, monkeypatch
):
    """実run_gate→main経路でfsync障害後の偽完成markerを拒否する。"""
    original_save = evidence.save_new
    original_gate = quality.run_gate

    def denied(descriptor):
        """最終保存中のfsyncを失敗させる。"""
        raise OSError('final fsync denied')

    def save(path, text):
        """qualityの最後のflush後だけで障害を起こす。"""
        if path.name == 'quality.json':
            with monkeypatch.context() as patch:
                patch.setattr(evidence.os, 'fsync', denied)
                original_save(path, text)
        else:
            original_save(path, text)

    def runner(step, root, log):
        """旧検査の成功はそのまま保存する。"""
        return _fake_result(step, log, 0)

    def gate(root, output, *, research_group=None):
        """実公開集約と最終保存を使う。外部検査だけを模擬する。"""
        return original_gate(ROOT, output, runner, research_group=research_group)

    monkeypatch.setattr(evidence, 'save_new', save)
    monkeypatch.setattr(quality, 'run_gate', gate)
    monkeypatch.setattr(quality, 'ROOT', tmp_path)
    assert quality.main([]) == 1
    output = next((tmp_path / 'evaluation_results').glob('quality-*'))
    assert not (output / 'quality.json').exists()
    assert evidence.verify_publication(output)


@pytest.fixture(scope='module')
def journal_template(tmp_path_factory):
    """実pytestでfixture内metadataと2つの直列testを記録し、改変前の原本にする。"""
    program = (
        'import pytest\n'
        'from tools.evidence_plugin import record_expectation, record_observation\n'
        '@pytest.fixture\n'
        'def observed():\n'
        ' record_expectation("fixture", inputs=1, expected=1, expectation_kind="fixed", '
        'model="fixture lifecycle", contract="journal v1", implementation="observed")\n'
        ' record_observation("fixture", 1)\n'
        ' yield\n'
        ' record_observation("fixture", 1)\n'
        'def test_first(observed):\n assert True\n'
        'def test_second():\n assert True\n'
    )
    return _sample_evidence(tmp_path_factory.mktemp('journal-template'), program)


@pytest.fixture
def journal_sample(tmp_path, journal_template):
    """原本は変更せず、各改変ケース専用の新規領域へ複製する。"""
    source, result = journal_template
    output = tmp_path / 'bundle'
    shutil.copytree(source, output)
    return output, {**result}


def _mutate_journal(path, mutation):
    """元のphase結果とJUnitを変えず、連番を振り直して状態違反だけを作る。"""
    events = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
    start = next(index for index, event in enumerate(events) if event['kind'] == 'test_start')
    finish = next(index for index, event in enumerate(events) if event['kind'] == 'test_finish')
    nodeid = events[start]['nodeid']
    if mutation == 'duplicate_finish':
        events.insert(finish, dict(events[finish]))
    elif mutation == 'early_finish':
        event = events.pop(finish)
        events.insert(start + 1, event)
    elif mutation in ('late_teardown', 'late_observation'):
        index = next(
            index
            for index, event in enumerate(events)
            if (
                event['kind'] == 'phase' and event.get('when') == 'teardown'
                if mutation == 'late_teardown'
                else event['kind'] == 'observation'
            )
        )
        event = events.pop(index)
        finish = next(index for index, item in enumerate(events) if item['kind'] == 'test_finish')
        events.insert(finish + 1, event)
    elif mutation == 'late_expectation':
        event = dict(next(event for event in events if event['kind'] == 'expectation'))
        events.insert(finish + 1, event)
    elif mutation == 'late_artifact':
        source = path.parent / 'referenced.json'
        source.write_text('{"run_id":"source","schema_version":5}', encoding='utf-8')
        events.insert(
            finish + 1,
            {
                **events[start],
                'kind': 'artifact',
                'path': str(source),
                'sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                'artifact_kind': 'checkpoint',
                'source_run_id': 'source',
                'source_schema': 5,
            },
        )
    elif mutation == 'overlap':
        index = next(
            index
            for index, event in enumerate(events)
            if event['kind'] == 'test_start' and index > start
        )
        event = events.pop(index)
        events.insert(start + 1, event)
    elif mutation == 'duplicate_session_start':
        events.insert(1, dict(events[0]))
    elif mutation == 'duplicate_session_finish':
        events.insert(len(events) - 1, dict(events[-1]))
    elif mutation == 'early_session_finish':
        events.insert(start, events.pop())
    elif mutation in ('duplicate_selected', 'late_selected'):
        index = next(index for index, event in enumerate(events) if event['kind'] == 'selected')
        if mutation == 'duplicate_selected':
            events.insert(index, dict(events[index]))
        else:
            event = events.pop(index)
            start = next(index for index, item in enumerate(events) if item['kind'] == 'test_start')
            events.insert(start + 1, event)
    elif mutation == 'late_collection':
        events.insert(
            finish + 1,
            {**events[0], 'kind': 'collection', 'outcome': 'skipped', 'collection_nodeid': 'late'},
        )
    elif mutation == 'unknown_kind':
        events.insert(1, {**events[0], 'kind': 'not_supported'})
    elif mutation in ('unknown_version', 'missing_version', 'boolean_version'):
        for event in events:
            if mutation == 'missing_version':
                event.pop('format_version', None)
            else:
                event['format_version'] = True if mutation == 'boolean_version' else 999
    elif mutation == 'nodeless_phase':
        event = dict(next(event for event in events if event['kind'] == 'phase'))
        events.insert(finish, {**event, 'nodeid': None})
    elif mutation == 'session_with_nodeid':
        events[-1]['nodeid'] = nodeid
    elif mutation == 'invalid_selected':
        next(event for event in events if event['kind'] == 'selected')['nodeids'] = [{}]
    elif mutation == 'after_session':
        events.append(dict(events[finish]))
    else:
        raise AssertionError('unknown test mutation: ' + mutation)
    for index, event in enumerate(events):
        event['sequence'] = index
    path.write_text('\n'.join(json.dumps(event) for event in events) + '\n', encoding='utf-8')


JOURNAL_MUTATIONS = [
    ('duplicate_finish', 'duplicate_test_finish'),
    ('early_finish', 'test_finish_before_phases'),
    ('late_teardown', 'event_outside_active_test'),
    ('late_expectation', 'event_outside_active_test'),
    ('late_observation', 'event_outside_active_test'),
    ('late_artifact', 'event_outside_active_test'),
    ('overlap', 'overlapping_test_start'),
    ('duplicate_session_start', 'duplicate_session_start'),
    ('duplicate_session_finish', 'duplicate_session_finish'),
    ('early_session_finish', 'session_finish_before_end'),
    ('duplicate_selected', 'duplicate_selected'),
    ('late_selected', 'test_before_selection'),
    ('late_collection', 'collection_after_selection'),
    ('unknown_kind', 'unknown_event_kind'),
    ('unknown_version', 'unsupported_journal_version'),
    ('missing_version', 'unsupported_journal_version'),
    ('boolean_version', 'unsupported_journal_version'),
    ('nodeless_phase', 'event_outside_active_test'),
    ('session_with_nodeid', 'session_nodeid_invalid'),
    ('invalid_selected', 'invalid_selected_nodeids'),
    ('after_session', 'event_outside_session'),
]


@pytest.mark.parametrize('mutation,reason', JOURNAL_MUTATIONS)
def test_evidence_journal_lifecycle_rejects_resequenced_events(journal_sample, mutation, reason):
    """正しい連番・phase/JUnit合格だけでは、不正な開始終了をcompleteにしない。"""
    output, result = journal_sample
    _mutate_journal(output / 'pytest/events.jsonl', mutation)
    record = evidence.collect_step(output, 'bundle', result)
    assert result['passed']
    assert record['collection_status'] == 'incomplete'
    assert any(reason in error for error in record['errors']), record['errors']


def test_evidence_journal_lifecycle_accepts_fixture_metadata_and_serial_tests(journal_sample):
    """setup報告前/teardown報告前のmetadataと同一checkの複数観測を正常受理する。"""
    output, result = journal_sample
    record = evidence.collect_step(output, 'bundle', result)
    assert record['collection_status'] == 'complete', record['errors']
    assert [test['outcome'] for test in record['tests']] == ['passed', 'passed']
    assert len(record['tests'][0]['observations']) == 2


@pytest.mark.parametrize('step_name', ['pytest', 'smoke'])
@pytest.mark.parametrize('mutation', ['duplicate_finish', 'early_finish', 'unknown_version'])
def test_evidence_journal_lifecycle_failure_reaches_public_gate(tmp_path, step_name, mutation):
    """実公開集約で不正journalのhashを取得しても、元検査を保ってgateを失敗させる。"""

    def runner(step, root, log):
        """外部品質コマンドのみ模擬し、対象stepの新規journalを改変する。"""
        result = _fake_result(step, log, 0)
        if step.name == step_name:
            _mutate_journal(log.parent / step_name / 'events.jsonl', mutation)
        return result

    output = tmp_path / 'run'
    report = quality.run_gate(ROOT, output, runner)
    assert all(item['passed'] for item in report['steps'] if item['name'] != 'evidence')
    assert not report['steps'][-1]['passed']
    assert not report['passed']
    stored = json.loads((output / 'quality.json').read_text(encoding='utf-8'))
    bundle = json.loads((output / 'evidence.json').read_text(encoding='utf-8'))
    assert not stored['passed']
    assert bundle['collection_status'] == 'incomplete'
    assert evidence.verify_publication(output) == ['collection_incomplete']


@pytest.mark.parametrize('mutation', ['duplicate_finish', 'early_finish'])
def test_evidence_journal_lifecycle_failure_reaches_cli(tmp_path, monkeypatch, mutation):
    """外部コマンド模擬でも実main→run_gate→保存を通し、不正証拠で終了0にしない。"""
    original_gate = quality.run_gate

    def runner(step, root, log):
        """旧検査結果を成功のまま保ち、pytest journalだけに状態違反を作る。"""
        result = _fake_result(step, log, 0)
        if step.name == 'pytest':
            _mutate_journal(log.parent / 'pytest/events.jsonl', mutation)
        return result

    def gate(root, output, *, research_group=None):
        """実際のモデル/環境照合と集約を保ち、保存先のみ一時領域にする。"""
        return original_gate(ROOT, output, runner, research_group=research_group)

    monkeypatch.setattr(quality, 'ROOT', tmp_path)
    monkeypatch.setattr(quality, 'run_gate', gate)
    assert quality.main([]) == 1
    output = next((tmp_path / 'evaluation_results').glob('quality-*'))
    assert not json.loads((output / 'quality.json').read_text(encoding='utf-8'))['passed']


STRICT_SCOPE_PATHS = (
    'harness/statistics.py',
    'reversi_player/reversi.py',
    'harness/openings.py',
    'harness/protocol.py',
    'harness/search_budget.py',
    'harness/contracts.py',
    'harness/analysis.py',
    'harness/evaluate.py',
    'reversi_player/ai_engine.py',
)


def _assert_scope_diagnostics(result, expected, root):
    """独立した全パス・追加行・codeの一致を要求し、別エラーによるnonzeroを拒否する。"""
    assert result.returncode == 1, result.stdout + result.stderr
    assert not result.stderr, result.stderr
    matches = re.findall(r'^(.*?):(\d+): error: .*?\[([a-z-]+)\]\s*$', result.stdout, re.MULTILINE)
    actual = []
    for path, line, code in matches:
        normalized = Path(path.replace('\\', '/'))
        if normalized.is_absolute():
            normalized = normalized.relative_to(root)
        actual.append((normalized.as_posix(), int(line), code))
    assert result.stdout.count(': error:') == len(actual), result.stdout
    assert len(actual) == len(set(actual)), result.stdout
    assert set(actual) == expected, result.stdout
    return actual


def _run_scope_probes(root, directory, paths, omit_shadow=None):
    """新規領域にshadowと原診断を保存してfresh起動する。共有結果は呼出し側で検証する。"""
    directory.mkdir()
    step = next(step for step in quality.required_steps(root) if step.name == 'typing')
    command = [*step.command, '--cache-dir', str(directory / 'mypy-cache')]
    expected = set()
    sources = {}
    for relative_path in paths:
        source = root / relative_path
        text = (
            source.read_text(encoding='utf-8')
            + '\n\ndef _strict_scope_probe(value):\n'
            + '    """型検査対象からの漏れを検出するための一時的な未注釈関数。"""\n'
            + '    return value\n'
        )
        shadow = directory / 'shadows' / relative_path
        shadow.parent.mkdir(parents=True, exist_ok=True)
        evidence.save_new(shadow, text.replace('\n', os.linesep))
        line = ast.parse(text).body[-1].lineno
        expected.add((relative_path, line, 'no-untyped-def'))
        sources[relative_path] = {
            'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
            'shadow': str(shadow),
            'shadow_sha256': hashlib.sha256(shadow.read_bytes()).hexdigest(),
            'expected_line': line,
        }
        if relative_path != omit_shadow:
            command.extend(['--shadow-file', str(source), str(shadow)])
    inputs = {
        'command': command,
        'sources': sources,
        'config_sha256': hashlib.sha256((root / 'pyproject.toml').read_bytes()).hexdigest(),
    }
    evidence.save_new(directory / 'inputs.json', evidence.encoded_json(inputs))
    record_expectation(
        'scope-batch-execution',
        inputs=inputs,
        expected=sorted(expected),
        expectation_kind='fixed',
        model='docs/harness_architecture.md:11',
        contract='docs/harness_contracts.md:13.3',
        implementation='mypy --no-incremental',
    )
    started = time.perf_counter()
    result = subprocess.run(
        command, cwd=root, capture_output=True, text=True, encoding='utf-8', timeout=60
    )
    elapsed = time.perf_counter() - started
    evidence.save_new(directory / 'stdout.txt', result.stdout)
    evidence.save_new(directory / 'stderr.txt', result.stderr)
    observation = {
        'exit_code': result.returncode,
        'seconds': elapsed,
        'directory': str(directory),
        'stdout_sha256': hashlib.sha256((directory / 'stdout.txt').read_bytes()).hexdigest(),
        'stderr_sha256': hashlib.sha256((directory / 'stderr.txt').read_bytes()).hexdigest(),
    }
    evidence.save_new(directory / 'result.json', evidence.encoded_json(observation))
    record_observation('scope-batch-execution', observation)
    return result, expected, sources


@pytest.fixture(scope='module')
def strict_scope_batch(tmp_path_factory, request):
    """9caseのchecker起動だけを共有する。Fullではrun所有領域へ原証拠を残す。"""
    step_directory = request.config.getoption('verification_evidence_dir', default=None)
    parent = Path(step_directory) if step_directory else tmp_path_factory.mktemp('strict-scope')
    directory = parent / 'typing-probes'
    result, expected, sources = _run_scope_probes(ROOT, directory, STRICT_SCOPE_PATHS)
    return result, expected, sources, directory


@pytest.mark.parametrize('relative_path', STRICT_SCOPE_PATHS)
def test_promoted_modules_are_checked_by_configured_strict_gate(strict_scope_batch, relative_path):
    """元9caseを維持し、各対象の診断と全集合を共有原出力から独立に検証する。"""
    result, expected, sources, directory = strict_scope_batch
    target = (relative_path, sources[relative_path]['expected_line'], 'no-untyped-def')
    record_expectation(
        'scope-diagnostic',
        inputs={'path': relative_path, **sources[relative_path]},
        expected=list(target),
        expectation_kind='fixed',
        model='docs/harness_architecture.md:11',
        contract='docs/harness_contracts.md:13.3',
        implementation='tests/test_quality.py:_assert_scope_diagnostics',
    )
    record_observation(
        'scope-diagnostic',
        {
            'exit_code': result.returncode,
            'stdout': result.stdout,
            'stderr': result.stderr,
            'directory': str(directory),
        },
    )
    actual = _assert_scope_diagnostics(result, expected, ROOT)
    assert target in actual
    evidence.save_new(
        directory / (relative_path.replace('/', '-') + '.json'),
        evidence.encoded_json(
            {
                'path': relative_path,
                'expected': list(target),
                'actual': list(target),
                'source': sources[relative_path],
            }
        ),
    )


def test_scope_batch_real_missing_shadow_cannot_hide_behind_other_errors(tmp_path):
    """実17rootの検査で1shadowを外しても、残る8エラーで全件成功にはならない。"""
    result, expected, _ = _run_scope_probes(
        ROOT, tmp_path / 'missing-shadow', STRICT_SCOPE_PATHS, omit_shadow=STRICT_SCOPE_PATHS[0]
    )
    assert result.returncode == 1
    assert result.stdout.count('[no-untyped-def]') == 8, result.stdout
    with pytest.raises(AssertionError):
        _assert_scope_diagnostics(result, expected, ROOT)


def test_scope_batch_real_missing_root_is_detected(tmp_path):
    """importのない独立rootを1つ除き、共有実行でも対象漏れの負例を保持する。"""
    root = tmp_path / 'source'
    root.mkdir()
    paths = tuple(f'probe_{index}.py' for index in range(9))
    for path in paths:
        (root / path).write_text('VALUE: int = 1\n', encoding='utf-8')
    (root / 'pyproject.toml').write_text(
        '[tool.mypy]\nstrict = true\nfiles = ' + json.dumps(paths[:-1]) + '\n', encoding='utf-8'
    )
    result, expected, _ = _run_scope_probes(root, tmp_path / 'missing-root', paths)
    assert result.returncode == 1
    assert result.stdout.count('[no-untyped-def]') == 8, result.stdout
    with pytest.raises(AssertionError):
        _assert_scope_diagnostics(result, expected, root)


def test_scope_batch_shadow_retains_legacy_platform_bytes(tmp_path, monkeypatch):
    """旧write_textの改行を保ち、診断だけ一致してshadow bytesが変わる退行を防ぐ。"""
    root = tmp_path / 'source'
    root.mkdir()
    (root / 'pyproject.toml').write_text('[tool.mypy]\nstrict=true\n', encoding='utf-8')
    source = root / 'sample.py'
    source.write_text('VALUE: int = 1\n', encoding='utf-8')
    reference = tmp_path / 'legacy.py'
    reference.write_text(
        source.read_text(encoding='utf-8')
        + '\n\ndef _strict_scope_probe(value):\n'
        + '    """型検査対象からの漏れを検出するための一時的な未注釈関数。"""\n'
        + '    return value\n',
        encoding='utf-8',
    )

    def runner(command, **kwargs):
        """ここでは保存bytesだけを比較し、実mypyの検出能力は別回帰で確認する。"""
        return subprocess.CompletedProcess(command, 1, '', '')

    monkeypatch.setattr(subprocess, 'run', runner)
    _, _, sources = _run_scope_probes(root, tmp_path / 'probe', ('sample.py',))
    assert Path(sources['sample.py']['shadow']).read_bytes() == reference.read_bytes()


def test_openings_typing_keeps_unchecked_generator_metadata_opaque(tmp_path):
    """未検証metadataからseedを安全に取得できると型検査が誤認する変更を検出する。"""
    source = ROOT / 'harness/openings.py'
    shadow = tmp_path / 'openings.py'
    shadow.write_text(
        source.read_text(encoding='utf-8')
        + '\n\ndef _unchecked_generator_probe(population: _Population) -> int:\n'
        + '    return population["generator"]["seed"]\n',
        encoding='utf-8',
    )
    step = next(step for step in quality.required_steps(ROOT) if step.name == 'typing')
    result = subprocess.run(
        [
            *step.command,
            '--cache-dir',
            str(tmp_path / 'mypy-cache'),
            '--shadow-file',
            str(source),
            str(shadow),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding='utf-8',
        timeout=60,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert 'openings.py:' in result.stdout
    assert '[index]' in result.stdout


def _check_contract_type_boundaries(source):
    """原構造のcastを許さず、既存33＋Phase 9の4局所操作ビューを固定する。"""
    tree = ast.parse(source, type_comments=True)
    assert not tree.type_ignores
    assert not any(
        isinstance(node, ast.Name)
        and node.id in ('Any', 'no_type_check')
        or isinstance(node, ast.Attribute)
        and node.attr in ('Any', 'cast', 'no_type_check')
        or isinstance(node, ast.alias)
        and (
            node.name in ('Any', 'no_type_check') or node.name == 'cast' and node.asname is not None
        )
        for node in ast.walk(tree)
    )
    actual = sorted(
        ast.unparse(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'cast'
    )
    expected = [
        'cast(str, case_id)',
        "cast('list[str]', record.get('response'))",
        "cast(str, game['error']['kind'])",
        "cast('int | float', item['search_elapsed_ns'])",
        "cast('int | float', item['search_elapsed_ns'])",
        "cast('Iterable[object]', first)",
        "cast('Iterable[object]', second)",
        "cast(str, error['kind'])",
        "cast('Position', tuple(cast('Iterable[int]', move['position'])))",
        "cast('Iterable[int]', move['position'])",
        "cast('Iterable[int]', move['position'])",
        "cast('Position', tuple(cast('Iterable[int]', position)))",
        "cast(str, conditions.get('budget_policy'))",
        "cast(str, item['code'])",
        "cast(str, item['code'])",
        "cast(str, item['code'])",
        "cast(str, item.get('path', 'timing'))",
        "cast(str, item['status'])",
        'cast(str, incompatibility)',
        "cast(int, manifest.get('selection_seed'))",
        "cast(int, manifest.get('selection_seed'))",
        "cast(str, validation.get('reason', 'trace_not_verified'))",
        "cast('_Role', label)",
        "cast('_Role', label)",
        "cast('_BudgetState', trace['status'])",
        "cast(str, validation.get('reason', 'not_verified'))",
        "cast(int, specification.get('bootstrap_seed'))",
        'cast(list[str], outputs)',
        'cast(list[str], outputs)',
        "cast('Callable[..., object]', getattr(value, 'get'))",
        "cast('Callable[[object, str | int], object]', operator.getitem)",
        "cast('Iterable[object]', value)",
        "cast('Callable[[object, str, object], None]', operator.setitem)",
        "cast('Callable[[str, object], object]', getattr(_get_field(conditions, 'budget_config_hashes', {}), 'pop'))",
        "cast(int, before.get('schema_version', 1))",
        "cast(int, after.get('schema_version', 1))",
        "cast(str, artifact['path'])",
        "cast('Iterable[int]', position)",
        "cast('Iterable[int]', position)",
        "cast('Iterable[object]', position)",
    ]
    assert actual == sorted(expected)


def test_contract_typing_limits_views_and_preserves_raw_boundary():
    _check_contract_type_boundaries((ROOT / 'harness/contracts.py').read_text(encoding='utf-8'))


@pytest.mark.parametrize('mutation', ['any', 'whole_structure', 'alias', 'ignore'])
def test_contract_typing_boundary_guard_rejects_mutations(mutation):
    source = (ROOT / 'harness/contracts.py').read_text(encoding='utf-8')
    additions = {
        'any': '\nfrom typing import Any\n',
        'whole_structure': "\n_extra = cast('_SourceReport', {})\n",
        'alias': "\nfrom typing import cast as unchecked\n_extra = unchecked('_Timing', {})\n",
        'ignore': '\n_extra = None  # type: ignore\n',
    }
    with pytest.raises(AssertionError):
        _check_contract_type_boundaries(source + additions[mutation])


@pytest.mark.parametrize('field', ['decoded', 'snapshot', 'reference_ns'])
@pytest.mark.parametrize('result_type', ['object', 'int'])
def test_contract_typing_does_not_certify_raw_metadata(tmp_path, field, result_type):
    source = ROOT / 'harness/contracts.py'
    argument, expression = {
        'decoded': ('decoded: _Decoded', "decoded['conditions']['seed']"),
        'snapshot': ('inspection: _Inspection', "inspection['snapshot']['seed']"),
        'reference_ns': ('summary: _Summary', "summary['A']['search_sum_ns']"),
    }[field]
    shadow = tmp_path / source.name
    shadow.write_text(
        source.read_text(encoding='utf-8')
        + f'\n\ndef _unchecked_contract_probe({argument}) -> {result_type}:\n'
        + '    """未検証metadataの数値保証を拒否する。"""\n'
        + f'    return {expression}\n',
        encoding='utf-8',
    )
    step = next(step for step in quality.required_steps(ROOT) if step.name == 'typing')
    result = subprocess.run(
        [
            *step.command,
            '--cache-dir',
            str(tmp_path / 'mypy-cache'),
            '--shadow-file',
            str(source),
            str(shadow),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding='utf-8',
        timeout=60,
    )
    if result_type == 'int':
        assert result.returncode == 1 and '[return-value]' in result.stdout, (
            result.stdout + result.stderr
        )
    else:
        assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('mutation', [False, True])
def test_contract_typing_dependency_accepts_readonly_command_sequence(tmp_path, mutation):
    """commandsのlist castを不要にし、依存側が読み取り専用という前提を型で固定する。"""
    source = ROOT / 'harness/search_budget.py'
    body = (
        '    commands.append({})\n'
        if mutation
        else '    validate_child_lifecycle(None, commands, None, {})\n'
    )
    shadow = tmp_path / source.name
    shadow.write_text(
        source.read_text(encoding='utf-8')
        + '\n\ndef _readonly_commands_probe(commands: Sequence[_CommandRecord]) -> None:\n'
        + '    """列の非変更契約を検査する。"""\n'
        + body,
        encoding='utf-8',
    )
    step = next(step for step in quality.required_steps(ROOT) if step.name == 'typing')
    result = subprocess.run(
        [
            *step.command,
            '--cache-dir',
            str(tmp_path / 'mypy-cache'),
            '--shadow-file',
            str(source),
            str(shadow),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding='utf-8',
        timeout=60,
    )
    if mutation:
        assert result.returncode == 1 and '[attr-defined]' in result.stdout, (
            result.stdout + result.stderr
        )
    else:
        assert result.returncode == 0, result.stdout + result.stderr


def _check_budget_type_boundaries(source):
    """raw全体の型逃げを認めず、局所演算と既存検査後の6ビューへ限定する。"""
    tree = ast.parse(source, type_comments=True)
    assert not tree.type_ignores
    assert not any(
        isinstance(node, ast.Name)
        and node.id in ('Any', 'no_type_check')
        or isinstance(node, ast.Attribute)
        and node.attr in ('Any', 'cast', 'no_type_check')
        or isinstance(node, ast.alias)
        and node.name in ('Any', 'no_type_check')
        for node in ast.walk(tree)
    )
    actual = sorted(
        ast.unparse(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'cast'
    )
    expected = [
        "cast(str, status['reasons'][0]['code'])",
        'cast(int, search_interval[0])',
        'cast(int, search_interval[1])',
        "cast('_WorkLimitKey', limit_key)",
        "cast(int, event['model_load_end_ns'])",
        "cast(int, event['search_start_ns'])",
    ]
    assert actual == sorted(expected)


def test_budget_typing_limits_cast_to_documented_local_views():
    _check_budget_type_boundaries((ROOT / 'harness/search_budget.py').read_text(encoding='utf-8'))


@pytest.mark.parametrize('mutation', ['any', 'cast', 'ignore'])
def test_budget_typing_boundary_guard_rejects_mutations(mutation):
    source = (ROOT / 'harness/search_budget.py').read_text(encoding='utf-8')
    additions = {
        'any': '\nfrom typing import Any\n',
        'cast': '\nfrom typing import cast\n_extra = cast(object, None)\n',
        'ignore': '\n_extra = None  # type: ignore\n',
    }
    with pytest.raises(AssertionError):
        _check_budget_type_boundaries(source + additions[mutation])


@pytest.mark.parametrize('field', ['search', 'measurement'])
@pytest.mark.parametrize('result_type', ['object', 'int'])
def test_budget_typing_does_not_certify_opaque_metadata(tmp_path, field, result_type):
    """原値をobjectとして使うことは許し、静的int保証だけを拒否する。"""
    source = ROOT / 'harness/search_budget.py'
    if field == 'search':
        signature = 'config: _BudgetConfig'
        expression = "config['search']['model_id']"
    else:
        signature = 'validation: _TraceValidation'
        expression = "validation['measurements'][0]['nodes']"
    shadow = tmp_path / source.name
    shadow.write_text(
        source.read_text(encoding='utf-8')
        + f'\n\ndef _unchecked_budget_probe({signature}) -> {result_type}:\n'
        + '    """未検証metadataの過剰な保証を検出する静的プローブ。"""\n'
        + f'    return {expression}\n',
        encoding='utf-8',
    )
    step = next(step for step in quality.required_steps(ROOT) if step.name == 'typing')
    result = subprocess.run(
        [
            *step.command,
            '--cache-dir',
            str(tmp_path / 'mypy-cache'),
            '--shadow-file',
            str(source),
            str(shadow),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding='utf-8',
        timeout=60,
    )
    if result_type == 'int':
        assert result.returncode == 1 and '[return-value]' in result.stdout, (
            result.stdout + result.stderr
        )
    else:
        assert result.returncode == 0, result.stdout + result.stderr


def _check_protocol_type_boundaries(source):
    """動的な型逃げを、承認した終了時刻転記のcast1か所以外へ拡大させない。"""
    tree = ast.parse(source, type_comments=True)
    assert not tree.type_ignores
    assert not any(
        isinstance(node, ast.Name)
        and node.id in ('Any', 'no_type_check')
        or isinstance(node, ast.Attribute)
        and node.attr in ('Any', 'cast', 'no_type_check')
        for node in ast.walk(tree)
    )
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'cast'
    ]
    assert len(calls) == 1
    assert ast.unparse(calls[0]) == "cast(int, self.lifecycle['exit_observed_ns'])"
    player = next(
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'Player'
    )
    finish = next(
        node for node in player.body if isinstance(node, ast.FunctionDef) and node.name == 'finish'
    )
    assert calls[0] in list(ast.walk(finish))


def test_protocol_typing_limits_cast_to_observed_exit_view():
    _check_protocol_type_boundaries((ROOT / 'harness/protocol.py').read_text(encoding='utf-8'))


@pytest.mark.parametrize('mutation', ['any', 'cast', 'ignore', 'decorator'])
def test_protocol_typing_boundary_guard_rejects_mutations(mutation):
    """原本を変えずにguardへ改変を与え、抑制の追加を見逃さないことを確かめる。"""
    source = (ROOT / 'harness/protocol.py').read_text(encoding='utf-8')
    if mutation == 'any':
        changed = source + '\n_opaque: Any\n'
    elif mutation == 'cast':
        changed = source + '\n_other = cast(int, 1)\n'
    elif mutation == 'ignore':
        changed = source.replace('import os', 'import os  # type: ignore', 1)
    else:
        changed = source.replace('    def finish', '    @no_type_check\n    def finish', 1)
    assert changed != source
    with pytest.raises(AssertionError):
        _check_protocol_type_boundaries(changed)


@pytest.mark.parametrize('overclaim', [False, True])
def test_protocol_typing_legacy_frequency_is_not_certified(tmp_path, overclaim):
    """旧v1の未検証周波数をintとする型の過剰保証を、実gate argvで検出する。"""
    source = ROOT / 'harness/protocol.py'
    text = source.read_text(encoding='utf-8')
    if overclaim:
        changed = text.replace(
            'qpc_frequency_hz: NotRequired[object]', 'qpc_frequency_hz: NotRequired[int | None]', 1
        )
        assert changed != text
        text = changed
    shadow = tmp_path / 'protocol.py'
    shadow.write_text(
        text
        + '\n\ndef _unchecked_frequency_probe(clock: _ClockDescriptor) -> int:\n'
        + '    frequency = clock.get("qpc_frequency_hz")\n'
        + '    if frequency is None:\n        return 0\n'
        + '    return frequency\n',
        encoding='utf-8',
    )
    step = next(step for step in quality.required_steps(ROOT) if step.name == 'typing')
    result = subprocess.run(
        [
            *step.command,
            '--cache-dir',
            str(tmp_path / 'mypy-cache'),
            '--shadow-file',
            str(source),
            str(shadow),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding='utf-8',
        timeout=60,
    )
    assert result.returncode == (0 if overclaim else 1), result.stdout + result.stderr
    if not overclaim:
        assert '[return-value]' in result.stdout


def _check_reversi_dynamic_boundary(source):
    """本体の限定的動的境界を検査する。type ignoreもASTへ取り込んで拒否する。"""
    tree = ast.parse(source, type_comments=True)
    position = next(
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'Pos'
    )
    equality = next(
        node
        for node in position.body
        if isinstance(node, ast.FunctionDef) and node.name == '__eq__'
    )
    allowed = [equality.args.args[1].annotation, equality.returns]
    assert all(
        node in allowed
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and node.id == 'Any'
    )
    assert not tree.type_ignores
    assert not any(
        isinstance(node, ast.Name)
        and node.id in ('cast', 'no_type_check')
        or isinstance(node, ast.Attribute)
        and node.attr in ('cast', 'no_type_check')
        for node in ast.walk(tree)
    )


def _check_analysis_type_boundaries(source, module):
    """限定操作以外のcast/Any/ignoreを拒否し、原値を有効構造へ昇格させない。"""
    tree = ast.parse(source, type_comments=True)
    assert not tree.type_ignores
    assert not any(
        isinstance(node, ast.Attribute)
        and node.attr in ('Any', 'cast', 'no_type_check')
        or isinstance(node, ast.Name)
        and node.id == 'no_type_check'
        or isinstance(node, ast.alias)
        and (node.name == 'no_type_check' or node.name == 'cast' and node.asname is not None)
        for node in ast.walk(tree)
    )
    any_uses = [node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == 'Any']
    any_imports = [
        node for node in ast.walk(tree) if isinstance(node, ast.alias) and node.name == 'Any'
    ]
    if module == 'statistics':
        assert len(any_uses) == len(any_imports) == 1
        assert any(
            ast.unparse(node) == 'values: list[Any] = []'
            for node in ast.walk(tree)
            if isinstance(node, ast.AnnAssign)
        )
    else:
        assert not any_uses and not any_imports
    actual = sorted(
        ast.unparse(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'cast'
    )
    expected = {
        'analysis': [
            "cast('Sized', value)",
            "cast('Callable[[Mapping[str, object]], object]', getattr(result, 'update'))",
            "cast('Callable[[], Iterable[object]]', getattr(configs, 'values'))",
            "cast('Mapping[str, object]', inspection['snapshot']['analysis_spec'])",
            "cast('Mapping[str, object]', inspections[0]['snapshot']['analysis_spec'])",
            "cast('Mapping[str, object]', snapshot.get('analysis_spec', {}))",
            "cast('Mapping[str, object]', snapshots[0].get('conditions', {}))",
            "cast(int, inspection['population']['verified_N'])",
            "cast(int, inspection['population']['verified_N'])",
            "cast(float, assessment['confidence'])",
            "cast(float, assessment['confidence'])",
            "cast(int, conditions['planned_games'])",
            "cast(int, conditions['planned_games'])",
            "cast(int, inspections[0]['population']['verified_N'])",
            'cast(float, confidence)',
            'cast(float, confidence)',
            "cast(float, _item_field(interval, 'lower'))",
            "cast(int, spec['bootstrap_replicates'])",
            "cast(int, spec['bootstrap_replicates'])",
            "cast(int, spec['bootstrap_seed'])",
            "cast(int, spec['bootstrap_seed'])",
            "cast(str, result['analysis_id'])",
        ],
        'statistics': [
            "cast('Callable[[str], object]', getattr(game.get('colors', {}), 'get'))",
            "cast('Callable[[], Iterable[tuple[object, object]]]', getattr(game.get('seeds', {}), 'items'))",
        ],
    }
    assert actual == sorted(expected[module])


@pytest.mark.parametrize('module', ['analysis', 'statistics'])
def test_analysis_typing_limits_operation_views(module):
    _check_analysis_type_boundaries(
        (ROOT / 'harness' / (module + '.py')).read_text(encoding='utf-8'), module
    )


@pytest.mark.parametrize('mutation', ['raw', 'result', 'any', 'ignore', 'alias', 'decorator'])
def test_analysis_typing_boundary_guard_rejects_mutations(mutation):
    source = (ROOT / 'harness/analysis.py').read_text(encoding='utf-8')
    addition = {
        'raw': "\n_bad = cast('_SourceReport', raw)\n",
        'result': "\n_bad = cast('Mapping[str, object]', result)\n",
        'any': '\nfrom typing import Any\n',
        'ignore': '\n_bad = None  # type: ignore\n',
        'alias': "\nfrom typing import cast as unchecked\n_bad = unchecked('_Inspection', raw)\n",
        'decorator': '\nfrom typing import no_type_check as unchecked\n',
    }[mutation]
    with pytest.raises(AssertionError):
        _check_analysis_type_boundaries(source + addition, 'analysis')


def test_analysis_typing_opaque_values_are_not_numeric_certificates(tmp_path):
    """派生game・未検証case ID・解析Mappingが、型だけでintへ昇格しない。"""
    probe = tmp_path / 'opaque_probe.py'
    probe.write_text(
        'from harness.contracts import _Inspection, _SourceReport\n'
        'from harness.statistics import _PairScore\n'
        'from harness.analysis import estimate\n'
        'def valid_game(inspection: _Inspection) -> object:\n'
        ' """派生fieldを未知値のまま返す。"""\n'
        ' return inspection["derived"]["games"][0]["score_a"]\n'
        'def invalid_game(inspection: _Inspection) -> int:\n'
        ' """型だけで未検証fieldを数値認定できないことを確認する。"""\n'
        ' return inspection["derived"]["games"][0]["score_a"]\n'
        'def valid_case(pair: _PairScore) -> object:\n'
        ' """未検証の原case IDを返す。"""\n'
        ' return pair["case_id"]\n'
        'def invalid_case(pair: _PairScore) -> int:\n'
        ' """算術のcase IDを整数へ過剰保証しない。"""\n'
        ' return pair["case_id"]\n'
        'def valid_result(report: _SourceReport) -> object:\n'
        ' """解析結果を原field型のまま読む。"""\n'
        ' return estimate(report)["point_rate"]\n'
        'def invalid_result(report: _SourceReport) -> int:\n'
        ' """解析の状態確認なしに整数認定できないことを確認する。"""\n'
        ' return estimate(report)["point_rate"]\n',
        encoding='utf-8',
    )
    step = next(step for step in quality.required_steps(ROOT) if step.name == 'typing')
    result = subprocess.run(
        [*step.command, '--cache-dir', str(tmp_path / 'mypy-cache'), str(probe)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding='utf-8',
        timeout=60,
    )
    assert result.returncode == 1 and result.stdout.count('[return-value]') == 3, (
        result.stdout + result.stderr
    )
    assert result.stdout.count(': error:') == 3, result.stdout + result.stderr


def test_reversi_dynamic_annotations_stay_at_legacy_comparison_boundary():
    """比較の既存動的境界以外へAnyや検査回避を広げる変更を検出する。"""
    _check_reversi_dynamic_boundary(
        (ROOT / 'reversi_player/reversi.py').read_text(encoding='utf-8')
    )


@pytest.mark.parametrize('mutation', ['argument', 'alias', 'ignore', 'cast', 'decorator'])
def test_reversi_dynamic_boundary_guard_rejects_mutated_source(mutation):
    """制限guard自体が無効になっていないことを、原本を変えずに検証する。"""
    source = (ROOT / 'reversi_player/reversi.py').read_text(encoding='utf-8')
    if mutation == 'argument':
        modified = source.replace('color: str', 'color: Any', 1)
    elif mutation == 'alias':
        modified = source + '\n_unbounded_type: Any\n'
    elif mutation == 'ignore':
        modified = source.replace('import random', 'import random  # type: ignore', 1)
    elif mutation == 'cast':
        modified = source + '\n_unbounded_value = typing.cast(object, None)\n'
    else:
        modified = source.replace('    def __eq__', '    @no_type_check\n    def __eq__', 1)
    assert modified != source
    with pytest.raises(AssertionError):
        _check_reversi_dynamic_boundary(modified)


def _check_evaluate_type_boundaries(source):
    """取得の8局所ビュー以外の型逃げを拒否し、原証拠の全体castを許さない。"""
    tree = ast.parse(source, type_comments=True)
    assert not tree.type_ignores
    assert not any(
        isinstance(node, ast.Name)
        and node.id in ('Any', 'no_type_check')
        or isinstance(node, ast.Attribute)
        and node.attr in ('Any', 'cast', 'no_type_check')
        or isinstance(node, ast.alias)
        and (
            node.name in ('Any', 'no_type_check') or node.name == 'cast' and node.asname is not None
        )
        for node in ast.walk(tree)
    )
    actual = sorted(
        ast.unparse(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'cast'
    )
    assert actual == sorted(
        [
            "cast('Callable[[Mapping[str, object]], object]', getattr(target, 'update'))",
            "cast('Position', tuple(cast('Iterable[int]', position)))",
            "cast('Iterable[int]', position)",
            "cast('Iterable[object]', move['position'])",
            "cast('Iterable[object]', position)",
            "cast(float, contracts._item_field(margin_interval, 'lower'))",
            "cast(float, report['statistics']['mean_margin'])",
            "cast(float, report['statistics']['point_rate'])",
            "cast(float, contracts._item_field(interval, 'lower'))",
            "cast('str | None', report.get('run_id', report.get('analysis_id')))",
        ]
    )


def test_evaluate_typing_limits_operation_views():
    _check_evaluate_type_boundaries((ROOT / 'harness/evaluate.py').read_text(encoding='utf-8'))


@pytest.mark.parametrize('mutation', ['raw', 'result', 'any', 'ignore', 'alias', 'decorator'])
def test_evaluate_typing_boundary_guard_rejects_mutations(mutation):
    source = (ROOT / 'harness/evaluate.py').read_text(encoding='utf-8')
    additions = {
        'raw': "\n_bad = cast('_SourceReport', raw)\n",
        'result': "\n_bad = cast('_Game', result)\n",
        'any': '\nfrom typing import Any\n',
        'ignore': '\n_bad = None  # type: ignore\n',
        'alias': "\nfrom typing import cast as unchecked\n_bad = unchecked('_Game', raw)\n",
        'decorator': '\nfrom typing import no_type_check as unchecked\n',
    }
    with pytest.raises(AssertionError):
        _check_evaluate_type_boundaries(source + additions[mutation])


def test_evaluate_typing_opaque_fields_and_call_arguments_are_not_certified(tmp_path):
    """未知値/部分得点はint認定せず、汎用_callも位置引数の型を検査する。"""
    probe = tmp_path / 'evaluation_opaque_probe.py'
    program = [
        'from harness.evaluate import _Case, _call',
        'from harness.contracts import _Game, _SourceReport',
        'from harness.search_budget import _TraceValidation',
        'def raw_position(case: _Case) -> int:',
        ' """未検証座標を整数と偽認定させない。"""',
        ' return case["moves"][0]["position"]',
        'def raw_statistic(report: _SourceReport) -> int:',
        ' """解析結果の未知fieldを整数と偽認定させない。"""',
        ' return report["statistics"]["point_rate"]',
        'def raw_artifact(trace: _TraceValidation) -> int:',
        ' """原artifactを型だけで検証済み値にしない。"""',
        ' return trace["artifact"]',
        'def unfinished_score(game: _Game) -> float:',
        ' """未終局のNoneを得点と偽認定させない。"""',
        ' return game["score_a"]',
        'def requires_integer(value: int) -> int:',
        ' """ラッパー越しでも引数制約を保つ。"""',
        ' return value',
        '_call("A", requires_integer, "invalid")',
        '_call("A", requires_integer, 1)',
    ]
    probe.write_text('\n'.join(program) + '\n', encoding='utf-8')
    step = next(step for step in quality.required_steps(ROOT) if step.name == 'typing')
    result = subprocess.run(
        [*step.command, '--cache-dir', str(tmp_path / 'mypy-cache'), str(probe)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding='utf-8',
        timeout=60,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.count('[return-value]') == 4, result.stdout + result.stderr
    assert result.stdout.count(': error:') == 5, result.stdout + result.stderr
    assert '[arg-type]' in result.stdout, result.stdout + result.stderr
