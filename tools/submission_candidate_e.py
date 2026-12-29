"""Candidate-Eの正式独立評価を事前登録と起動ゲートで管理する。

Candidate-Dのランナーと凍結Candidate-C用Bアダプターを再利用し、Candidate-E
固有のモジュール名・研究群・pair名・環境記録段階・Markdown見出しだけを
差し替える。候補AはEval-1B L4評価器とSpeed-3 s5の3オプションを実行入口で
適用し、TTは評価設定の既定0を使う。
"""

from __future__ import annotations

from tools import submission_candidate_c as candidate_c
from tools import submission_candidate_d as candidate_d

ROOT = candidate_d.ROOT
DEFAULT_CONFIG = ROOT / 'benchmark_sets/submission_candidate_e/template.json'


class Campaign(candidate_d.Campaign):
    """Candidate-Eの正式評価を共通ランナーの契約を保って管理する。

    凍結Candidate-Cを比較対象Bとする起動アダプターはCandidate-Dから継承する。
    検証エラー名は共通ランナーとの後方互換のため共通の名称を保つ。
    """

    module = 'tools.submission_candidate_e'
    research_group = 'research-candidate-e'
    pair_group = 'e'
    stage = 'candidate-e'
    draft_output_root = 'evaluation_results/submission-e/_draft'
    markdown_label = 'Candidate-E'


def main() -> int:
    """Candidate-Eの plan/register/launch/status/analyze/archive CLIを実行する。"""
    return candidate_c.main(
        campaign_type=Campaign,
        default_config=DEFAULT_CONFIG,
        description=__doc__,
    )


if __name__ == '__main__':
    raise SystemExit(main())
