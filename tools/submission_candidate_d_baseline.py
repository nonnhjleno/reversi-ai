"""凍結Candidate-Cを通常起動の設定のまま、評価用trace付きで実行するアダプター。

凍結済み提出候補Candidate-Cは ``REVERSI_EVAL_CONFIG`` が渡されると ``none``
予算の免除を解釈できない。Bの比較条件は提出時の通常起動（6.5秒時間探索、
``adap-d3-ekh-m1``、bitboard、manual-mobility、TT無効）を変えないことなので、
評価環境変数を退避・除去したうえで通常起動と同じ既定選択子を構成し、
検証用のSearchTraceだけを外側から接続する。
"""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import sys
from typing import cast
from unittest.mock import patch

Raw = dict[str, object]


def _as_object(value: object, message: str) -> Raw:
    """JSONから読んだ値が辞書であることを確認して返す。"""
    if not isinstance(value, dict):
        raise ValueError(message)
    return cast(Raw, value)


def run_child(runtime: Path, role: str) -> None:
    """凍結Candidate-CのBプロセスを通常設定のまま起動し、traceを接続する。

    凍結資産のコードとファイルは改変しない。``runtime`` は展開済みの凍結
    ディレクトリ、``role`` は ``'B'`` のみを受け付ける。``purpose`` が
    ``game`` のときは免除baseline用に探索measurementを除いたコマンド記録だけを
    残し、``probe`` では通常のtraceイベントを残す。
    """
    if role != 'B':
        raise ValueError('candidate_d_baseline_role_mismatch')
    context = _as_object(
        json.loads(os.environ['REVERSI_EVAL_TRACE_CONTEXT']),
        'candidate_d_baseline_context_invalid',
    )
    config = _as_object(
        json.loads(Path(os.environ['REVERSI_EVAL_CONFIG']).read_bytes()),
        'candidate_d_baseline_config_invalid',
    )
    trace_path = Path(os.environ['REVERSI_EVAL_TRACE'])
    if context.get('player') != role or context.get('purpose') not in ('game', 'probe'):
        raise ValueError('candidate_d_baseline_role_or_purpose_mismatch')
    budget = _as_object(config.get('budget'), 'candidate_d_baseline_budget_invalid')
    if budget.get('kind') != 'none' or config.get('search') != {}:
        raise ValueError('candidate_d_baseline_budget_mismatch')

    # 評価用の環境変数を凍結mainへ渡さず、登録済みの通常起動プロファイルを使う。
    for key in tuple(os.environ):
        if key.startswith('REVERSI_'):
            del os.environ[key]

    sys.path.insert(0, str(runtime))
    engine = runpy.run_path(str(runtime / 'reversi.py'))
    trace_module = engine['search_trace']
    timed = engine['timed_search']
    if (
        context.get('host_clock') != trace_module.clock_descriptor()
        or context.get('requested_config_sha256')
        != sha256(trace_module._canonical(config).encode()).hexdigest()
    ):
        raise ValueError('candidate_d_baseline_clock_or_config_identity_mismatch')

    legal, apply_move = engine['legal_moves_for'], engine['apply_move']
    # 凍結Candidate-Cのmainが明示設定なしで構成する既定の6.5秒選択子と同じ値。
    controller = timed.TimedSelector(
        legal,
        apply_move,
        timed.load_policy(research_depth='time'),
        limit_ns=timed.MAX_TIME_BUDGET_NS,
        tt_capacity=0,
        move_ordering='adap-d3-ekh-m1',
        board_backend='bitboard',
        bitboard_evaluator=trace_module.direct_evaluator(
            'rows', 'bitboard', None, manual='manual-mobility'
        ),
    )
    trace = trace_module.SearchTrace(
        config,
        context,
        trace_path,
        engine['_CHILD_ENTRY_NS'],
        0,
        'iterative',
        True,
        legal,
        apply_move,
    )
    trace._timed = controller
    trace._measure_iterations = False
    if context['purpose'] == 'game':
        emit = trace._emit

        def emit_command(event: Raw) -> None:
            """免除baselineのgame traceではgenmoveをコマンド記録へ縮約する。"""
            if event.get('type') == 'genmove':
                event = {
                    key: event[key]
                    for key in (
                        'command',
                        'command_index',
                        'command_id',
                        'command_received_ns',
                        'process_session_id',
                        'process_generation',
                        'measurement_thread_id',
                        'response_ready_ns',
                    )
                }
                event['type'] = 'command'
            emit(event)

        with (
            patch.object(trace, '_emit', emit_command),
            patch.object(trace_module, 'load', return_value=trace),
        ):
            engine['main']()
    else:
        with patch.object(trace_module, 'load', return_value=trace):
            engine['main']()


if __name__ == '__main__':
    raise ValueError('candidate_d_baseline_is_an_adapter_only')
