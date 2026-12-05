"""Manual-Bの評価履歴からJSON・CSV・Markdownを生成する。"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import TYPE_CHECKING

from tools.manual_b_state import BASELINE, FEATURES, LIMITS, STAGES, Event, Progress, weights_id
from tools.phase7_longrun_os import replace_json

if TYPE_CHECKING:
    from tools.manual_b_backend import Raw


def write_report(output: Path, status: Raw, events: list[Event], state: Progress) -> None:
    """追加対局なしで候補別集計とManual-C向け情報を保存する。"""
    if state.phase != 'complete':
        raise ValueError('cannot report an incomplete campaign')
    by_stage: dict[str, list[dict[str, object]]] = {stage: [] for stage in STAGES}
    updates = {feature: {'increase': 0, 'decrease': 0} for feature in FEATURES[1:]}
    for entry in state.route:
        prior, after = entry['before'], entry['after']
        if not isinstance(prior, list) or not isinstance(after, list):
            raise ValueError('invalid coordinate update export')
        if changed := [(a, b) for a, b in zip(prior, after, strict=True) if a != b]:
            ((a, b),) = changed
            updates[str(entry['feature'])]['increase' if b > a else 'decrease'] += 1

    tabular = io.StringIO(newline='')
    writer = csv.writer(tabular)
    writer.writerow(
        [
            'stage',
            'round',
            'coordinate',
            'candidate_id',
            'candidate',
            'opponent',
            'games',
            'win',
            'loss',
            'draw',
            'point_rate',
            'mean_margin',
            'point_ci',
            'margin_ci',
            'cache_hit',
            'wall_seconds',
            'raw_evidence_sha256',
        ]
    )
    for event in events:
        req, result = event['request'], event['result']
        candidate = weights_id(tuple(req['candidate']))
        points = result['points_twice'] / (2 * result['games'])
        margin = result['margin_sum'] / result['games']
        metrics = result['metrics']
        by_stage[req['stage']].append(
            {
                'id': candidate,
                'request': req,
                'games': result['games'],
                'point_rate': points,
                'mean_margin': margin,
                'metrics': metrics,
                'cache_hit': event['cache_hit'],
                'evaluation_seconds': event['seconds'],
                'evidence_sha256': result['evidence_sha256'],
            }
        )
        writer.writerow(
            [
                req['stage'],
                req['round'],
                req['coordinate'],
                candidate,
                req['candidate'],
                req['opponent'],
                result['games'],
                metrics['win'],
                metrics['loss'],
                metrics['draw'],
                points,
                margin,
                metrics['point_ci'],
                metrics['margin_ci'],
                event['cache_hit'],
                event['seconds'],
                result['evidence_sha256'],
            ]
        )

    reasons = {
        'b1': None,
        'b2': None if by_stage['b2'] else '各巡回の終了係数がW0と同じ',
        'b3': None if by_stage['b3'] else 'B2通過候補なし',
        'b4': None if by_stage['b4'] else 'B3通過候補なし',
    }
    text = [
        '# Ranger Manual-B 自動実験報告',
        '',
        f'実験ID `{status["experiment"]}`。基準係数は `{BASELINE}`。',
        '数値は先後交換ペアを集計した開発評価の観測値。',
        '',
        '| 段階 | 評価候補 | 新規適格局 | 実行・再照合秒 | 実施状況 |',
        '| --- | ---: | ---: | ---: | --- |',
    ]
    for stage in STAGES:
        games = status['completed_games'][stage]
        seconds = sum(e['seconds'] for e in events if e['request']['stage'] == stage)
        text.append(
            f'| {stage.upper()} | {len(by_stage[stage])} | {games} | {seconds:.2f} | {reasons[stage] or "完了"} |'
        )
    text += [
        '',
        '## 評価段階別の結果',
        '',
        '| 係数 | B2 固定D3 | B3 固定D5 | B4 MT |',
        '| --- | --- | --- | --- |',
    ]
    vectors = list(
        dict.fromkeys(
            tuple(e['request']['candidate']) for e in events if e['request']['stage'] != 'b1'
        )
    )
    for weights in vectors:
        cells = []
        for stage in ('b2', 'b3', 'b4'):
            later = next(
                (
                    e['result']
                    for e in events
                    if e['request']['stage'] == stage
                    and tuple(e['request']['candidate']) == weights
                ),
                None,
            )
            if later is None:
                cells.append('未実施')
            else:
                rate = later['points_twice'] / (2 * later['games'])
                margin = later['margin_sum'] / later['games']
                cells.append(f'{rate:.2%} ／ {margin:+.2f}石')
        text.append(f'| {weights} | {" | ".join(cells)} |')
    text += [
        '',
        '## 係数更新と運用候補',
        '',
        f'探索終了時の係数 `{state.weights}`。MT進行候補 `{state.finalist}`。',
        f'Manual-Cに渡す暫定係数 `{state.recommendation}`。',
        '候補の採用と提出版への反映は研究レビューで判断する。',
        '',
        '| 巡回 | 特徴 | 更新前 | 更新後 | 勝ち点率 | 平均石差 | 判定 |',
        '| --- | --- | --- | --- | ---: | ---: | --- |',
    ]
    for entry in state.route:
        candidates = entry['candidates']
        if not isinstance(candidates, list):
            raise ValueError('invalid candidate export')
        for row in candidates:
            games = row['games']
            rate = row['points_twice'] / (2 * games)
            margin = row['margin_sum'] / games
            text.append(
                f'| {entry["round"]} | {entry["feature"]} | {entry["before"]} | {entry["after"]} | '
                f'{rate:.2%} | {margin:+.2f} | {row["decision"]} |'
            )
    text += [
        '',
        '## 費用と原証拠',
        '',
        f'評価処理時間 {status["recorded_evaluation_s"]:.1f}秒。'
        f'別途、ペア実行の記録では境界の確認・待機 {status["recorded_boundary_wait_and_check_s"]:.1f}秒、'
        f'起動再試行の実行 {status["recorded_startup_retry_s"]:.1f}秒。'
        f'キャッシュ命中 {status["cache_hits"]}件、回避 {status["avoided_games"]}局、'
        f'同じ評価をやり直した場合との差の推定 {status["estimated_saved_s"]:.1f}秒。',
        'ペアbootstrapの区間、深度・速度・安全性、序盤・中盤・終盤の診断は集計JSONに記録。',
        '',
        '[集計JSON](summary.json) ・ [候補別CSV](candidate-results.csv) ・ '
        '[Manual-C引継ぎ](manual-c-handoff.json) ・ [実行登録](registration.json)',
        '',
    ]
    summary = {
        'status': 'complete',
        'progress': status,
        'stages': by_stage,
        'stage_skip_reasons': reasons,
        'registered_caps': LIMITS,
        'coefficient_updates': updates,
        'recommendation': list(state.recommendation),
    }
    handoff = {
        'baseline': list(BASELINE),
        'provisional_weights': list(state.recommendation),
        'change': [a - b for a, b in zip(state.recommendation, BASELINE, strict=True)],
        'coordinate_end': list(state.weights),
        'mt_candidate': list(state.finalist) if state.finalist else None,
        'updates': updates,
        'round_ends': [list(weights) for weights in state.rounds],
        'round_path': state.route,
        'rankings': state.rankings,
        'stage_diagnostics': by_stage,
        'cost': status,
        'review_required': True,
        'phase_features': None,
    }
    (output / 'candidate-results.csv').write_text(
        tabular.getvalue(), encoding='utf-8-sig', newline=''
    )
    (output / 'history.jsonl').write_text(
        ''.join(
            json.dumps(item, ensure_ascii=False, allow_nan=False) + '\n' for item in state.route
        ),
        encoding='utf-8',
    )
    replace_json(output / 'manual-c-handoff.json', handoff)
    replace_json(
        output / 'candidate-weights.json',
        {
            'specification': 'manual-mobility',
            'weights': list(state.recommendation),
            'id': weights_id(state.recommendation),
            'review_required': True,
        },
    )
    (output / 'report.md').write_text('\n'.join(text), encoding='utf-8')
    replace_json(output / 'summary.json', summary)
