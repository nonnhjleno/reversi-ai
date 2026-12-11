"""Manual-Bの座標探索と評価段階を、保存した評価列から復元する。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Literal, TypedDict

type Weights = tuple[int, ...]
type Stage = Literal['b1', 'b2', 'b3', 'b4', 'c1', 'c2', 'c3', 'c4']
type Mode = Literal['D3', 'D5', 'MT']

STAGES: tuple[Stage, Stage, Stage, Stage] = ('b1', 'b2', 'b3', 'b4')
MODES: dict[Stage, Mode] = {
    'b1': 'D3',
    'b2': 'D3',
    'b3': 'D5',
    'b4': 'MT',
    'c1': 'D3',
    'c2': 'D3',
    'c3': 'D5',
    'c4': 'MT',
}
BASELINE = (100, 32, 5, -6, 25, -35, -12, 0)
FEATURES = (
    'Corner',
    'Mobility',
    'Potential Mobility',
    'Frontier',
    'Stable Edge',
    'Empty Corner X',
    'Empty Corner C',
    'Discs',
)
ORDER = (1, 7, 2, 6, 4, 5, 3)
STEPS = (0, 8, 2, 2, 6, 9, 3, 2)
BOUNDS = ((100, 100), (8, 56), (0, 11), (-12, 0), (7, 43), (-62, -8), (-21, -3), (-6, 6))
LIMITS: dict[Stage, int] = {'b1': 1008, 'b2': 72, 'b3': 48, 'b4': 24}
MAX_ROUNDS = 3
MAX_EVALUATIONS = 42
SPEC = 'manual-mobility:8-features:black-perspective:divisor-5000:existing-clip-terminal'

STAGE_NAMES = ('Early', 'Middle', 'Late')
STAGED_BOUNDARIES = (24, 49)
STAGED_SPEC = (
    'manual-c:S05:24/49:leaf-occupancy:8-features:black:divisor-5000:existing-clip-terminal'
)


@dataclass(frozen=True)
class SearchDesign:
    """固定・段階別で個別に登録する係数座標と評価段階。"""

    spec: str
    baseline: Weights
    names: tuple[str, ...]
    order: tuple[int, ...]
    steps: Weights
    bounds: tuple[tuple[int, int], ...]
    stages: tuple[Stage, Stage, Stage, Stage]
    limits: dict[Stage, int]
    max_evaluations: int


FIXED_DESIGN = SearchDesign(
    SPEC, BASELINE, FEATURES, ORDER, STEPS, BOUNDS, STAGES, LIMITS, MAX_EVALUATIONS
)
STAGED_ORDER = tuple(feature + 8 * phase for feature in (1, 2, 7) for phase in range(3))
STAGED_DESIGN = SearchDesign(
    STAGED_SPEC,
    BASELINE * 3,
    tuple(f'{phase} {feature}' for phase in STAGE_NAMES for feature in FEATURES),
    STAGED_ORDER,
    tuple(STEPS[i % 8] if i in STAGED_ORDER else 0 for i in range(24)),
    tuple(
        BOUNDS[i % 8] if i in STAGED_ORDER else (BASELINE[i % 8], BASELINE[i % 8])
        for i in range(24)
    ),
    ('c1', 'c2', 'c3', 'c4'),
    {'c1': 1296, 'c2': 72, 'c3': 48, 'c4': 24},
    54,
)


def digest(value: object) -> str:
    """正規化したJSONのSHA-256を返す。"""
    data = json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False
    )
    return hashlib.sha256(data.encode('ascii')).hexdigest()


def weights_id(weights: Weights) -> str:
    """評価仕様と係数ベクトルを識別する。"""
    return digest([STAGED_SPEC if len(weights) == 24 else SPEC, weights])


def distance(weights: Weights, baseline: Weights = BASELINE) -> Fraction:
    """W0からの正規化L1距離を丸めずに返す。"""
    return sum(
        (
            Fraction(abs(value - base), max(1, abs(base)))
            for value, base in zip(weights, baseline, strict=True)
        ),
        Fraction(),
    )


def neighbors(
    weights: Weights, coordinate: int, step: int, *, design: SearchDesign = FIXED_DESIGN
) -> tuple[tuple[int, Weights], ...]:
    """減少、増加の順で範囲内の近傍を返す。現在値と重複する候補を省く。"""
    if coordinate not in design.order or step < 1 or len(weights) != len(design.baseline):
        raise ValueError('invalid coordinate or step')
    low, high = design.bounds[coordinate]
    result = []
    for direction in (-1, 1):
        value = min(high, max(low, weights[coordinate] + direction * step))
        if value != weights[coordinate]:
            candidate = (*weights[:coordinate], value, *weights[coordinate + 1 :])
            result.append((direction, candidate))
    return tuple(result)


class RequestData(TypedDict):
    """評価要求の永続化形式。"""

    stage: Stage
    candidate: list[int]
    opponent: list[int]
    round: int
    coordinate: int
    direction: int
    step: int


@dataclass(frozen=True)
class Request:
    """比較する係数と探索中の位置。座標は特徴量ベクトルの添字。"""

    stage: Stage
    candidate: Weights
    opponent: Weights
    round: int = 0
    coordinate: int = 0
    direction: int = 0
    step: int = 0

    def data(self) -> RequestData:
        """候補の順序と比較相手を含む保存形式へ変換する。"""
        return {
            'stage': self.stage,
            'candidate': list(self.candidate),
            'opponent': list(self.opponent),
            'round': self.round,
            'coordinate': self.coordinate,
            'direction': self.direction,
            'step': self.step,
        }


class Result(TypedDict):
    """原証拠から再構成する候補一件の集計。"""

    games: int
    points_twice: int
    margin_sum: int
    safe: bool
    metrics: dict[str, object]
    evidence_sha256: str


class Event(TypedDict):
    """評価完了と費用を記録する原子的な履歴単位。"""

    request: RequestData
    key: str
    result: Result
    cache_hit: bool
    seconds: float
    saved_seconds: float


@dataclass
class Progress:
    """評価履歴から一意に導かれる次の操作と採否。"""

    next: Request | None = None
    weights: Weights = BASELINE
    steps: Weights = STEPS
    rounds: list[Weights] = field(default_factory=list)
    route: list[dict[str, object]] = field(default_factory=list)
    rankings: dict[Stage, list[str]] = field(default_factory=dict)
    finalist: Weights | None = None
    recommendation: Weights = BASELINE
    phase: str = 'b1'
    stop: str | None = None


def _qualifies(result: Result, *, progress: bool) -> bool:
    """局所更新は50%超、別序盤への進行は55%以上を要求する。"""
    points = result['points_twice'] * 100
    denominator = 2 * result['games']
    threshold = points >= 55 * denominator if progress else points > 50 * denominator
    return result['safe'] and threshold and result['margin_sum'] > 0


def _priority(
    item: tuple[Request, Result],
    baseline: Weights,
) -> tuple[int, int, Fraction, int, str]:
    """勝ち点、石差、W0からの距離、登録順に従って並べる。"""
    request, result = item
    return (
        -result['points_twice'],
        -result['margin_sum'],
        distance(request.candidate, baseline),
        request.direction,
        weights_id(request.candidate),
    )


def reconstruct(
    events: list[Event], *, pairs_per_evaluation: int = 12, design: SearchDesign = FIXED_DESIGN
) -> Progress:
    """保存した対局結果を先頭から適用する。評価を再取得せず更新を一度だけ導く。"""
    if not 1 <= pairs_per_evaluation <= 12:
        raise ValueError('invalid paired opening count')
    games = 2 * pairs_per_evaluation
    c1, c2, c3, c4 = design.stages
    state = Progress(
        weights=design.baseline, steps=design.steps, recommendation=design.baseline, phase=c1
    )
    cursor = 0

    def priority(item: tuple[Request, Result]) -> tuple[int, int, Fraction, int, str]:
        """現在の実験のW0を基準に順位を決める。"""
        return _priority(item, design.baseline)

    def consume(request: Request) -> Result | None:
        nonlocal cursor
        state.phase = request.stage
        if cursor == len(events):
            state.next = request
            return None
        found = events[cursor]
        if found['request'] != request.data():
            raise ValueError(f'evaluation history differs at index {cursor}')
        result = found['result']
        if (
            result['games'] != games
            or not result['safe']
            or not 0 <= result['points_twice'] <= 2 * games
            or abs(result['margin_sum']) > 64 * games
        ):
            raise ValueError(f'ineligible result at index {cursor}')
        cursor += 1
        return result

    for round_number in range(1, MAX_ROUNDS + 1):
        round_start = state.weights
        updates = 0
        for coordinate in design.order:
            prior = state.weights
            step = state.steps[coordinate]
            candidates = []
            for direction, weights in neighbors(prior, coordinate, step, design=design):
                request = Request(c1, weights, prior, round_number, coordinate, direction, step)
                result = consume(request)
                if result is None:
                    return state
                candidates.append((request, result))
            passing = [row for row in candidates if _qualifies(row[1], progress=False)]
            winner = min(passing, key=priority) if passing else None
            if winner is not None:
                state.weights = winner[0].candidate
                updates += 1
            state.route.append(
                {
                    'round': round_number,
                    'feature': design.names[coordinate],
                    'coordinate': coordinate,
                    'step': step,
                    'before': list(prior),
                    'after': list(state.weights),
                    'candidates': [
                        {
                            'request': req.data(),
                            'id': weights_id(req.candidate),
                            'points_twice': result['points_twice'],
                            'games': result['games'],
                            'margin_sum': result['margin_sum'],
                            'decision': (
                                'accepted'
                                if winner is not None and req == winner[0]
                                else 'lost_tiebreak_or_rank'
                                if _qualifies(result, progress=False)
                                else 'below_update_threshold'
                            ),
                        }
                        for req, result in candidates
                    ],
                }
            )
        state.rounds.append(state.weights)
        if not updates:
            if all(state.steps[coordinate] == 1 for coordinate in design.order):
                state.stop = 'no_improvement_at_unit_steps'
                break
            state.steps = tuple(max(1, value // 2) if value else 0 for value in state.steps)
        if round_start == state.weights and updates:
            # Different coordinates cannot undo the preceding coordinate in this round.
            raise ValueError('invalid round path')
    if cursor > design.max_evaluations:
        raise ValueError('coordinate budget exceeded')
    if state.stop is None:
        state.stop = 'round_or_evaluation_limit'

    pool = [weights for weights in dict.fromkeys(state.rounds) if weights != design.baseline]
    promotions: tuple[tuple[Stage, int], ...] = ((c2, 2), (c3, 1))
    for stage, capacity in promotions:
        candidates = []
        for weights in pool:
            request = Request(stage, weights, design.baseline)
            result = consume(request)
            if result is None:
                return state
            candidates.append((request, result))
        ranked = sorted(candidates, key=priority)
        state.rankings[stage] = [weights_id(req.candidate) for req, _ in ranked]
        pool = [req.candidate for req, result in ranked if _qualifies(result, progress=True)][
            :capacity
        ]

    if pool:
        finalist = pool[0]
        state.finalist = finalist
        request = Request(c4, finalist, design.baseline)
        result = consume(request)
        if result is None:
            return state
        if _qualifies(result, progress=True):
            state.recommendation = finalist
    if cursor != len(events):
        raise ValueError('unexpected evaluations beyond the registered progression')
    for stage, limit in design.limits.items():
        if sum(e['result']['games'] for e in events if e['request']['stage'] == stage) > limit:
            raise ValueError(f'registered game budget exceeded: {stage}')
    state.phase = 'complete'
    return state
