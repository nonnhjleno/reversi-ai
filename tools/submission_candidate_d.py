"""Candidate-Dの正式独立評価を事前登録と起動ゲートで管理する。

Candidate-Cの共通ランナーを再利用し、Candidate-D固有のモジュール名・研究群・
pair名・環境記録段階・Markdown見出しだけを差し替える。TT容量は評価設定の
既定0を使い、環境変数 REVERSI_TT_CAPACITY は設定しない。
"""

from __future__ import annotations

from tools import submission_candidate_c as candidate_c

ROOT = candidate_c.ROOT
DEFAULT_CONFIG = ROOT / 'benchmark_sets/submission_candidate_d/template.json'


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


def main() -> int:
    """Candidate-Dの plan/register/launch/status/analyze/archive CLIを実行する。"""
    return candidate_c.main(
        campaign_type=Campaign,
        default_config=DEFAULT_CONFIG,
        description=__doc__,
    )


if __name__ == '__main__':
    raise SystemExit(main())
