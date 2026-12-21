"""Candidate-Dの正式独立評価を事前登録と起動ゲートで管理する。

Candidate-Cの共通ランナーを再利用し、Candidate-D固有のモジュール名・研究群・
pair名・環境記録段階・Markdown見出しだけを差し替える。TT容量は評価設定の
既定0を使い、環境変数 REVERSI_TT_CAPACITY は設定しない。
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

from tools import submission_candidate_c as candidate_c

ROOT = candidate_c.ROOT
DEFAULT_CONFIG = ROOT / 'benchmark_sets/submission_candidate_d/template.json'
Raw = dict[str, object]


class Campaign(candidate_c.Campaign):
    """Candidate-Dの正式評価を共通ランナーの契約を保って管理する。

    検証エラー名はCandidate-C共通ランナーとの後方互換のため共通の名称を保つ。
    """

    module = 'tools.submission_candidate_d'
    research_group = 'research-candidate-d'
    pair_group = 'd'
    stage = 'candidate-d'
    draft_output_root = 'evaluation_results/submission-d/_draft'
    markdown_label = 'Candidate-D'

    def _baseline_launcher(self) -> tuple[Path, str, Path] | None:
        """凍結Candidate-Cを通常起動設定で計測するB用launcherとアダプターを返す。"""
        instrumentation = cast(Raw, self.config['instrumentation'])
        expected = instrumentation.get('baseline_adapter_sha256')
        if expected is None:
            return None
        adapter = self.root / 'tools/submission_candidate_d_baseline.py'
        if candidate_c._sha(adapter) != expected:
            raise ValueError('candidate_d_baseline_adapter_hash_changed')
        launcher = self.output / 'launchers' / 'B.py'
        code = f"""import json, os, runpy, sys
from pathlib import Path
runtime = Path(__file__).resolve().parents[1] / 'frozen' / 'B'
context = json.loads(os.environ.get('REVERSI_EVAL_TRACE_CONTEXT') or '{{}}')
if context.get('purpose') == 'canary':
    for key in tuple(os.environ):
        if key.startswith('REVERSI_'):
            del os.environ[key]
    sys.path.insert(0, str(runtime))
    runpy.run_path(str(runtime / 'reversi.py'), run_name='__main__')
else:
    runpy.run_path({str(adapter)!r})['run_child'](runtime, 'B')
"""
        return launcher, code, adapter


def main() -> int:
    """Candidate-Dの plan/register/launch/status/analyze/archive CLIを実行する。"""
    return candidate_c.main(
        campaign_type=Campaign,
        default_config=DEFAULT_CONFIG,
        description=__doc__,
    )


if __name__ == '__main__':
    raise SystemExit(main())
