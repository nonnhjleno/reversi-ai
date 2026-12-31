"""Eval-3 の共通基盤（資産照合・候補評価器・教師指標・探索・環境記録）。

Stage A〜D の各ランナーはこのモジュールから固定資産、評価器候補、教師候補手の
集計、探索・回帰・終盤oracle、環境サンプル、チェックポイントと inventory を
共有する。Eval-2 以前の原証拠と固定資産は読み取り専用として扱う。
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import platform
import random
import shutil
import statistics
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter, process_time, sleep
from typing import Any, Literal, cast

from harness import referee
from reversi_player import ai_engine, timed_search
from reversi_player.bitboard import BitPosition
from reversi_player.eval_1b_fast import L4FastModel
from reversi_player.eval_1b_sparse import SparseModel as Eval1BModel
from reversi_player.eval_2_model import Eval2Model, load_model
from reversi_player.eval_3_model import (
    ArrayEval2Model,
    EvaluatorComponent,
    FastEval2Model,
    HybridEvaluator,
    IncrementalPatternModel,
    QuantizedEval2Model,
    component_from_eval2,
    component_from_leaf,
    project_model,
    table_memory_bytes,
)
from tools.eval_2_data import CandidatePosition, read_candidates
from tools.experiment_environment import (
    PowerPolicy,
    _cpu_probe,
    _idle_ticks,
    _load,
    _memory,
    read_power,
    stop_reason,
)
from tools.phase7_longrun_os import Busy, child, identity, lease, replace_json

ROOT = Path(__file__).resolve().parents[1]
# 研究worktreeからは兄弟ディレクトリ、統合後のmainからは複製された
# `evaluation_results/worktrees` を使う。固定資産の実bytesは呼出し側で照合する。
_LOCAL_WORKTREES = ROOT / 'evaluation_results' / 'worktrees'
WORKTREES = _LOCAL_WORKTREES if _LOCAL_WORKTREES.is_dir() else ROOT.parent
EXPERIMENT_ID = 'eval-3-20261227-01'

DB_PATH = WORKTREES / 'eval-1b/research_data/eval-1b/dataset.sqlite3'
DB_SHA256 = '1d56ea5a8641318962d91e5a281abc834a55a8ed1fac12926c43fa7b3b57fb6a'
L4_PATH = WORKTREES / 'eval-1b/research_data/eval-1b/fit-100000.json'
L4_SHA256 = '584b82be00d83353ec1bf049f7e68bc79f436dee07ac8d78c32bf7c0b3d78dff'
LINES_PATH = (
    WORKTREES
    / 'eval-2/research_data/eval-2-stage-a2/checkpoints/stage-101066-lines_lin_reg_r20.model.json'
)
LINES_SHA256 = '351a18c2c523e80cad3820a3dfe36481685991fcc8b9b65cb0fc90e2e0f06109'
RICH_PATH = (
    WORKTREES
    / 'eval-2/research_data/eval-2-stage-a2/checkpoints/stage-101066-rich_lin_reg_r20.model.json'
)
RICH_SHA256 = 'e0fa0e77cb4d77e62918c8dc3323d0293351c53413f555e4507a140e2975bc3b'
PROTECTED_PATH = WORKTREES / 'eval-2/research_data/eval-2-stage-a2/protected-games.json'
PROTECTED_SHA256 = '2d3a9e59838afd40750b1526075d781316d1088b532f2aa3d340a52cbf793fb8'
GA_PATH = (
    WORKTREES
    / 'game-analysis-1/evaluation_results/game-analysis-1/20261219-01/regression_benchmark.json'
)
GA_SHA256 = '4a48a874c0a15c495492d5573129f60d9ba4fd1cb138b289a2f69f1e939446c1'
OPENINGS_PATH = ROOT / 'benchmark_sets/phase0/development.json'
OPENINGS_SHA256 = '59dcc82a4365dfbad5403a834558fe66d8522c3e9d8d3a4cfaee7f388db34c13'
CANDIDATE_C_ZIP = (
    ROOT / 'submissions/candidate-c/ranger-candidate-c-adap-d3-ekh-m1-20261218-2a891a8.zip'
)
CANDIDATE_C_SHA256 = '0e0ac3ce5604684b50ca7b0dbfc5b82575e36c1a80a72c844f95593349c48d91'

STAGE_A_DIR = ROOT / 'research_data/eval-3-stage-a'
STAGE_B_DIR = ROOT / 'research_data/eval-3-stage-b'
STAGE_C_DIR = ROOT / 'research_data/eval-3-stage-c'
STAGE_D_DIR = ROOT / 'research_data/eval-3-stage-d'
STAGE_B_SELECTION = STAGE_B_DIR / 'selection.json'

S5_EVAL_OPTIONS = ('share_leaf_mask', 'skip_leaf_coordinates', 'known_coordinate')
DEFAULT_MIN_DISK = 8 * 1024**3
DEFAULT_MIN_MEM = 2 * 1024**3
OPENING_SEED = 20261224
OPENING_PAIR_COUNT = 20

FIXED_ASSETS: tuple[tuple[str, Path, str], ...] = (
    ('database', DB_PATH, DB_SHA256),
    ('l4_weights', L4_PATH, L4_SHA256),
    ('eval2_lines', LINES_PATH, LINES_SHA256),
    ('eval2_rich', RICH_PATH, RICH_SHA256),
    ('protected_games', PROTECTED_PATH, PROTECTED_SHA256),
    ('game_analysis_benchmark', GA_PATH, GA_SHA256),
    ('development_openings', OPENINGS_PATH, OPENINGS_SHA256),
    ('candidate_c_zip', CANDIDATE_C_ZIP, CANDIDATE_C_SHA256),
)

SOURCE_FILES: tuple[str, ...] = (
    'reversi_player/eval_3_model.py',
    'reversi_player/eval_2_model.py',
    'reversi_player/eval_2_features.py',
    'reversi_player/eval_2_patterns.py',
    'reversi_player/eval_1b_sparse.py',
    'reversi_player/eval_1b_fast.py',
    'reversi_player/eval_1_model.py',
    'reversi_player/manual_evaluation.py',
    'reversi_player/bitboard.py',
    'reversi_player/timed_search.py',
    'reversi_player/ai_engine.py',
    'harness/referee.py',
    'harness/openings.py',
    'harness/protocol.py',
    'tools/eval_2_data.py',
    'tools/eval_3_common.py',
)

PROJECTIONS: dict[str, tuple[str, tuple[str, ...]]] = {
    'lines_min4': ('lines', ('line4', 'diag6', 'edge8', 'diagonal8')),
    'lines_nocorner': ('lines', ('line4', 'edge8', 'diagonal8', 'line8_row2', 'diag6')),
    'rich_core6': (
        'rich',
        ('line4', 'edge8', 'diagonal8', 'corner3x3', 'line8_row2', 'diag6'),
    ),
    'rich_nocorner': (
        'rich',
        ('line4', 'edge8', 'diagonal8', 'line8_row2', 'diag6', 'line8_row3', 'diag7', 'diag5'),
    ),
}

TTConfig = Literal['off', 'tt_s4']


@dataclass(frozen=True)
class TTParameters:
    """探索へ渡す TT 設定。off は Eval-2 と同じ既定（容量0）を表す。"""

    name: TTConfig
    capacity: int
    key_mode: str
    replacement: str
    ways: int
    min_probe_depth: int
    min_store_depth: int
    move_ordering: bool
    value_reuse: bool
    iteration_reuse: bool

    def kwargs(self) -> dict[str, Any]:
        """search_iterative へ渡すキーワード引数を返す。"""
        if self.name == 'off':
            return {'tt_capacity': 0}
        return {
            'tt_capacity': self.capacity,
            'tt_key_mode': self.key_mode,
            'tt_replacement': self.replacement,
            'tt_ways': self.ways,
            'tt_min_probe_depth': self.min_probe_depth,
            'tt_min_store_depth': self.min_store_depth,
            'tt_move_ordering': self.move_ordering,
            'tt_value_reuse': self.value_reuse,
            'tt_iteration_reuse': self.iteration_reuse,
        }


TT_OFF = TTParameters('off', 0, 'object', 'tt1', 1, 0, 0, False, True, True)
TT_S4 = TTParameters('tt_s4', 262_144, 'packed', 'always', 1, 2, 2, True, True, True)


def tt_parameters(name: str) -> TTParameters:
    """TT 条件名から固定パラメータを返す。"""
    if name == 'off':
        return TT_OFF
    if name == 'tt_s4':
        return TT_S4
    raise ValueError(f'unknown_tt_mode: {name}')


def sha256_file(path: Path) -> str:
    """ファイル実 bytes の SHA-256 を返す。"""
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def sha256_text(text: str) -> str:
    """UTF-8 文字列の SHA-256 を返す。"""
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def canonical_digest(value: object) -> str:
    """JSON 正規化可能な値を決定的に直列化した SHA-256 を返す。"""
    return sha256_text(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')))


def verify_fixed_assets() -> dict[str, dict[str, object]]:
    """事前登録の固定資産8件を実 bytes で照合し、結果を返す。"""
    result: dict[str, dict[str, object]] = {}
    for key, path, expected in FIXED_ASSETS:
        if not path.is_file():
            raise ValueError(f'fixed_asset_missing: {key}: {path}')
        actual = sha256_file(path)
        if actual != expected:
            raise ValueError(f'fixed_asset_sha256_mismatch: {key}: {actual} != {expected}')
        result[key] = {
            'path': str(path),
            'sha256': actual,
            'size_bytes': path.stat().st_size,
        }
    return result


def source_fingerprints(extra: Iterable[str] = ()) -> dict[str, str | None]:
    """現行ソースファイル群の SHA-256 を返す。"""
    files = dict.fromkeys((*SOURCE_FILES, *extra))
    result: dict[str, str | None] = {}
    for relative in files:
        path = ROOT / relative
        result[relative] = sha256_file(path) if path.is_file() else None
    return result


def read_priority_and_affinity() -> dict[str, object]:
    """Windows で現在プロセスの優先度クラスと affinity mask を読む。"""
    result: dict[str, object] = {'priority_class': None, 'affinity_mask': None}
    if sys.platform != 'win32':
        return result
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.GetPriorityClass.argtypes = [ctypes.c_void_p]
    kernel.GetPriorityClass.restype = ctypes.c_uint32
    kernel.GetProcessAffinityMask.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel.GetProcessAffinityMask.restype = ctypes.c_int
    handle = kernel.GetCurrentProcess()
    priority = kernel.GetPriorityClass(handle)
    process_mask = ctypes.c_size_t()
    system_mask = ctypes.c_size_t()
    if kernel.GetProcessAffinityMask(handle, ctypes.byref(process_mask), ctypes.byref(system_mask)):
        result['affinity_mask'] = int(process_mask.value)
        result['system_affinity_mask'] = int(system_mask.value)
    result['priority_class'] = int(priority)
    return result


def pin_single_cpu() -> int | None:
    """許されている最小の論理 CPU 1個へ現在プロセスと子プロセスを固定する。"""
    if sys.platform != 'win32':
        return None
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.GetProcessAffinityMask.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel.GetProcessAffinityMask.restype = ctypes.c_int
    kernel.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    kernel.SetProcessAffinityMask.restype = ctypes.c_int
    handle = kernel.GetCurrentProcess()
    process_mask = ctypes.c_size_t()
    system_mask = ctypes.c_size_t()
    if not kernel.GetProcessAffinityMask(
        handle, ctypes.byref(process_mask), ctypes.byref(system_mask)
    ):
        raise OSError(ctypes.get_last_error(), 'GetProcessAffinityMask failed')
    available = int(process_mask.value) or int(system_mask.value)
    pinned = available & -available
    if not pinned or not kernel.SetProcessAffinityMask(handle, pinned):
        raise OSError(ctypes.get_last_error(), 'SetProcessAffinityMask failed')
    return pinned


def environment_sample() -> dict[str, Any]:
    """電源・メモリ・CPU canary・優先度・affinity・Python 情報を取得する。"""
    canary = _cpu_probe()
    return {
        'utc': datetime.now(timezone.utc).isoformat(),
        'power': read_power(),
        'memory': _memory(),
        'idle_ticks': _idle_ticks(),
        'disk_free_bytes': shutil.disk_usage(ROOT).free,
        'cpu_canary_ns': canary,
        'cpu_canary_median_ns': float(statistics.median(canary)),
        'process': read_priority_and_affinity(),
        'pid': os.getpid(),
        'python_executable': sys.executable,
        'python_version': platform.python_version(),
        'python_implementation': platform.python_implementation(),
        'platform': platform.platform(),
        'processor': platform.processor(),
        'cpu_count': os.cpu_count(),
        'cwd': str(Path.cwd()),
        'argv': list(sys.argv),
        'worker_cpu_seconds': process_time(),
    }


def interval_cpu_load(start: dict[str, Any], end: dict[str, Any]) -> float | None:
    """開始・終了サンプルの system idle/CPU 時間から区間のシステム負荷を返す。"""
    start_ticks = start.get('idle_ticks')
    end_ticks = end.get('idle_ticks')
    if not isinstance(start_ticks, tuple) or not isinstance(end_ticks, tuple):
        return None
    return _load(start_ticks, end_ticks)


def peak_working_set_bytes() -> int | None:
    """Windows API で現プロセスの peak working set bytes を返す。"""
    if sys.platform != 'win32':
        return None

    class _Counters(ctypes.Structure):
        _fields_ = [
            ('cb', ctypes.c_ulong),
            ('PageFaultCount', ctypes.c_ulong),
            ('PeakWorkingSetSize', ctypes.c_size_t),
            ('WorkingSetSize', ctypes.c_size_t),
            ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
            ('QuotaPagedPoolUsage', ctypes.c_size_t),
            ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
            ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
            ('PagefileUsage', ctypes.c_size_t),
            ('PeakPagefileUsage', ctypes.c_size_t),
        ]

    counters = _Counters()
    counters.cb = ctypes.sizeof(counters)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    psapi = ctypes.WinDLL('psapi', use_last_error=True)
    psapi.GetProcessMemoryInfo.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_Counters),
        ctypes.c_ulong,
    ]
    psapi.GetProcessMemoryInfo.restype = ctypes.c_int
    handle = kernel.GetCurrentProcess()
    if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
        return None
    return int(counters.PeakWorkingSetSize)


def check_resources(root: Path) -> dict[str, Any]:
    """AC 電源・空きメモリ・空きディスクを検証し、危険時は RuntimeError を送出する。"""
    power = read_power()
    mem = _memory()
    disk_free = shutil.disk_usage(root).free
    reason = stop_reason(power, PowerPolicy(battery_stop_percent=20, require_ac=True))
    if mem is None or int(mem['available_bytes']) < DEFAULT_MIN_MEM:
        raise RuntimeError('resource_stop: low_memory')
    if reason is not None or disk_free < DEFAULT_MIN_DISK:
        raise RuntimeError(f'resource_stop: {reason or "low_disk"}')
    return {
        'power': power,
        'available_memory_bytes': mem['available_bytes'],
        'disk_free_bytes': disk_free,
    }


def emit(root: Path, stage_id: str, **state: object) -> None:
    """監視状態と履歴を原子的に保存する。"""
    root.mkdir(parents=True, exist_ok=True)
    row: dict[str, object] = {
        'experiment': stage_id,
        'pid': os.getpid(),
        'worker_cpu_seconds': process_time(),
        'utc': datetime.now(timezone.utc).isoformat(),
        **state,
    }
    replace_json(root / 'state.json', row)
    with (root / 'events.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + '\n')


@dataclass(frozen=True)
class CandidateEvaluator:
    """研究候補の評価器と来歴。`stone` は常に黒視点の石差尺度を返す。"""

    candidate_id: str
    leaf: Callable[[BitPosition, str], float]
    masked: Callable[[BitPosition, str, int], float]
    stone: Callable[[BitPosition, str], float]
    table_bytes: int
    model_size_bytes: int
    source_models: tuple[str, ...]
    derived_config_sha256: str | None
    note: str

    def metadata(self) -> dict[str, object]:
        """結果 JSON へ保存する評価器メタデータを返す。"""
        return {
            'candidate_id': self.candidate_id,
            'table_bytes': self.table_bytes,
            'model_size_bytes': self.model_size_bytes,
            'source_models': list(self.source_models),
            'derived_config_sha256': self.derived_config_sha256,
            'note': self.note,
        }


def _make_eval2_candidate(
    candidate_id: str,
    model: Eval2Model,
    *,
    source_models: tuple[str, ...],
    derived_config_sha256: str | None,
    model_size_bytes: int,
    note: str,
) -> CandidateEvaluator:
    """Eval2Model 系評価器を共通の候補表現へ包む。"""
    table_bytes = table_memory_bytes(model)
    return CandidateEvaluator(
        candidate_id,
        model,
        model.unrolled,
        model.black_value,
        table_bytes,
        model_size_bytes,
        source_models,
        derived_config_sha256,
        note,
    )


def _projected_names_error(candidate_id: str) -> ValueError:
    return ValueError(f'unknown_projection: {candidate_id}')


class ModelBundle:
    """固定モデルを必要に応じて読み込み、Eval-3 候補 ID から評価器を構築する。

    既定では固定資産を照合する。対局ラッパーは親ランナーが開始時に同じ資産を
    照合済みのため `verify_assets=False` を指定し、子プロセス起動時の重複した
    大容量ファイル照合を省略できる。
    """

    def __init__(self, *, verify_assets: bool = True) -> None:
        if verify_assets:
            verify_fixed_assets()
        raw_l4 = json.loads(L4_PATH.read_bytes())
        self._l4_weights = tuple(
            tuple(int(value) for value in row) for row in raw_l4['models']['l4']
        )
        self._l4 = Eval1BModel(self._l4_weights)
        self._l4_fast = L4FastModel(self._l4_weights)
        self._lines: Eval2Model | None = None
        self._rich: Eval2Model | None = None
        self._cache: dict[str, CandidateEvaluator] = {}
        self.selection: dict[str, dict[str, object]] = {}
        if STAGE_B_SELECTION.is_file():
            raw = json.loads(STAGE_B_SELECTION.read_bytes())
            if isinstance(raw, dict) and isinstance(raw.get('hybrids'), dict):
                self.selection = {
                    str(key): cast(dict[str, object], value)
                    for key, value in cast(dict[str, object], raw['hybrids']).items()
                }
            else:
                self.selection = {
                    str(key): cast(dict[str, object], value)
                    for key, value in raw.items()
                    if isinstance(value, dict)
                }

    def l4_evaluator(self, candidate_id: str = 'eval1b_l4') -> CandidateEvaluator:
        """L4 評価器を返す。"""
        cached = self._cache.get(candidate_id)
        if cached is not None:
            return cached
        l4 = self._l4
        l4_weights = self._l4_weights
        table_bytes = sys.getsizeof(l4_weights) + sum(sys.getsizeof(row) for row in l4_weights)

        def leaf(board: BitPosition, turn: str) -> float:
            return l4(board, turn)

        def masked(board: BitPosition, turn: str, mask: int) -> float:
            return l4.unrolled(board, turn, mask)

        def stone(board: BitPosition, turn: str) -> float:
            return l4(board, turn) * 64.0

        evaluator = CandidateEvaluator(
            candidate_id,
            leaf,
            masked,
            stone,
            table_bytes,
            L4_PATH.stat().st_size,
            (L4_SHA256,),
            None,
            'Eval-1B L4 sparse model (normalized leaf * 64 as stone scale)',
        )
        self._cache[candidate_id] = evaluator
        return evaluator

    def l4_fast_evaluator(self, candidate_id: str = 'eval1b_l4_fast') -> CandidateEvaluator:
        """L4と完全同値な高速評価器を返す。"""
        cached = self._cache.get(candidate_id)
        if cached is not None:
            return cached
        l4 = self._l4_fast
        l4_weights = self._l4_weights
        table_bytes = sys.getsizeof(l4_weights) + sum(sys.getsizeof(row) for row in l4_weights)

        def leaf(board: BitPosition, turn: str) -> float:
            return l4(board, turn)

        def masked(board: BitPosition, turn: str, mask: int) -> float:
            return l4.unrolled(board, turn, mask)

        def stone(board: BitPosition, turn: str) -> float:
            return l4(board, turn) * 64.0

        evaluator = CandidateEvaluator(
            candidate_id,
            leaf,
            masked,
            stone,
            table_bytes,
            L4_PATH.stat().st_size,
            (L4_SHA256,),
            None,
            'Eval-1B L4 fully unrolled exact model (normalized leaf * 64 as stone scale)',
        )
        self._cache[candidate_id] = evaluator
        return evaluator

    def _base_model(self, family: str) -> Eval2Model:
        if family == 'lines':
            if self._lines is None:
                self._lines = load_model(LINES_PATH)
            return self._lines
        if family == 'rich':
            if self._rich is None:
                self._rich = load_model(RICH_PATH)
            return self._rich
        raise ValueError(f'unknown_model_family: {family}')

    def _base_source(self, family: str) -> tuple[Path, str]:
        if family == 'lines':
            return LINES_PATH, LINES_SHA256
        if family == 'rich':
            return RICH_PATH, RICH_SHA256
        raise ValueError(f'unknown_model_family: {family}')

    def eval2_evaluator(self, family: str, variant: str = 'base') -> CandidateEvaluator:
        """Eval-2 lines/rich の指定バリアントを返す。"""
        candidate_id = f'{variant}_{family}'
        cached = self._cache.get(candidate_id)
        if cached is not None:
            return cached
        base = self._base_model(family)
        path, source_sha = self._base_source(family)
        size = path.stat().st_size
        model: Eval2Model
        if variant == 'eval2':
            evaluator = _make_eval2_candidate(
                f'eval2_{family}',
                base,
                source_models=(source_sha,),
                derived_config_sha256=None,
                model_size_bytes=size,
                note='Eval-2 learned pattern evaluator (original)',
            )
        elif variant == 'fast':
            model = FastEval2Model.from_model(base, use_array=False)
            evaluator = _make_eval2_candidate(
                f'fast_{family}',
                model,
                source_models=(source_sha,),
                derived_config_sha256=canonical_digest({'variant': 'fast_tuple'}),
                model_size_bytes=size,
                note='generated model-specific ops, tuple phase tables',
            )
        elif variant == 'fast_array':
            model = FastEval2Model.from_model(base, use_array=True)
            evaluator = _make_eval2_candidate(
                f'fast_array_{family}',
                model,
                source_models=(source_sha,),
                derived_config_sha256=canonical_digest({'variant': 'fast_array'}),
                model_size_bytes=size,
                note='generated model-specific ops, array(d) phase tables',
            )
        elif variant == 'array':
            model = ArrayEval2Model.from_model(base)
            evaluator = _make_eval2_candidate(
                f'array_{family}',
                model,
                source_models=(source_sha,),
                derived_config_sha256=canonical_digest({'variant': 'array'}),
                model_size_bytes=size,
                note='original extraction, array(d) phase tables',
            )
        elif variant in ('quant16', 'quant8'):
            bits = 16 if variant == 'quant16' else 8
            model = QuantizedEval2Model.from_model(base, bits=bits)
            evaluator = _make_eval2_candidate(
                f'{variant}_{family}',
                model,
                source_models=(source_sha,),
                derived_config_sha256=canonical_digest({'variant': variant}),
                model_size_bytes=size,
                note=f'per-phase dynamic scale quantization to int{bits} array',
            )
        else:
            raise ValueError(f'unknown_eval2_variant: {variant}')
        self._cache[candidate_id] = evaluator
        return evaluator

    def projection_evaluator(self, candidate_id: str) -> CandidateEvaluator:
        """パターン射影モデルの評価器を返す。"""
        cached = self._cache.get(candidate_id)
        if cached is not None:
            return cached
        if candidate_id not in PROJECTIONS:
            raise _projected_names_error(candidate_id)
        family, names = PROJECTIONS[candidate_id]
        base = self._base_model(family)
        path, source_sha = self._base_source(family)
        model = project_model(base, names)
        evaluator = _make_eval2_candidate(
            candidate_id,
            model,
            source_models=(source_sha,),
            derived_config_sha256=canonical_digest(
                {'kind': 'projection', 'family': family, 'patterns': list(names)}
            ),
            model_size_bytes=path.stat().st_size,
            note=f'projected {family} patterns: {",".join(names)}',
        )
        self._cache[candidate_id] = evaluator
        return evaluator

    def make_hybrid(
        self,
        candidate_id: str,
        *,
        bounds: Sequence[int] | None = None,
        weights: Sequence[float] | None = None,
    ) -> CandidateEvaluator:
        """L4・lines・rich を混合する評価器を構築する。"""
        l4 = self.l4_evaluator()
        lines = self.eval2_evaluator('lines', 'eval2')
        rich = self.eval2_evaluator('rich', 'eval2')
        l4_component = component_from_leaf(l4.leaf, l4.masked)
        components: list[EvaluatorComponent] = [
            l4_component,
            component_from_eval2(self._base_model('lines')),
            component_from_eval2(self._base_model('rich')),
        ]
        hybrid = HybridEvaluator(
            components,
            bounds=bounds if bounds is not None else None,
            weights=weights if weights is not None else None,
        )
        spec: dict[str, object] = {
            'kind': 'hybrid',
            'components': ['eval1b_l4', 'eval2_lines', 'eval2_rich'],
            'bounds': list(bounds) if bounds is not None else None,
            'weights': [float(value) for value in weights] if weights is not None else None,
        }
        descriptor = canonical_digest(spec)
        evaluator = CandidateEvaluator(
            candidate_id,
            hybrid,
            hybrid.from_mask,
            hybrid.black_value,
            l4.table_bytes + lines.table_bytes + rich.table_bytes,
            L4_PATH.stat().st_size + LINES_PATH.stat().st_size + RICH_PATH.stat().st_size,
            (L4_SHA256, LINES_SHA256, RICH_SHA256),
            descriptor,
            (
                f'hybrid bounds={list(bounds)}'
                if bounds is not None
                else f'hybrid weights={[float(value) for value in (weights or ())]}'
            ),
        )
        return evaluator

    def hybrid_config(self, candidate_id: str) -> dict[str, object]:
        """Stage B の選択結果からハイブリッド設定を返す。"""
        if candidate_id not in self.selection:
            raise ValueError(f'hybrid_selection_missing: {candidate_id}')
        return self.selection[candidate_id]

    def evaluator(self, candidate_id: str) -> CandidateEvaluator:
        """候補 ID に対応する評価器を返す。"""
        if candidate_id in self._cache:
            return self._cache[candidate_id]
        if candidate_id == 'eval1b_l4':
            return self.l4_evaluator()
        if candidate_id == 'eval1b_l4_fast':
            return self.l4_fast_evaluator()
        if candidate_id in ('eval2_lines', 'eval2_rich'):
            family = candidate_id.split('_', 1)[1]
            evaluator = self.eval2_evaluator(family, 'eval2')
            self._cache[candidate_id] = evaluator
            return evaluator
        for variant in ('fast_array', 'fast', 'array', 'quant16', 'quant8'):
            for family in ('lines', 'rich'):
                if candidate_id == f'{variant}_{family}':
                    evaluator = self.eval2_evaluator(family, variant)
                    self._cache[candidate_id] = evaluator
                    return evaluator
        if candidate_id in PROJECTIONS:
            return self.projection_evaluator(candidate_id)
        if candidate_id in ('hybrid_phase', 'hybrid_blend', 'hybrid_tuned'):
            config = self.hybrid_config(candidate_id)
            bounds_raw = config.get('bounds')
            weights_raw = config.get('weights')
            bounds = cast(Sequence[int], bounds_raw) if bounds_raw is not None else None
            if weights_raw is not None:
                weights: Sequence[float] | None = cast(Sequence[float], weights_raw)
            elif bounds is not None:
                weights = None
            else:
                weights = (1.0, 1.0, 1.0)
            evaluator = self.make_hybrid(candidate_id, bounds=bounds, weights=weights)
            self._cache[candidate_id] = evaluator
            return evaluator
        raise ValueError(f'unknown_candidate: {candidate_id}')

    def incremental(self, family: str) -> tuple[IncrementalPatternModel, Eval2Model]:
        """差分更新研究用モデルと元モデルを返す。"""
        base = self._base_model(family)
        return IncrementalPatternModel(base), base


def split_name(game_id: str) -> str:
    """対局 ID の SHA-256 最下位ビットで tune / holdout_validation を決める。"""
    digest = hashlib.sha256(game_id.encode('ascii')).hexdigest()
    return 'tune' if (int(digest[-1], 16) & 1) == 0 else 'holdout_validation'


@dataclass(frozen=True)
class PreparedAction:
    """教師比較用に展開した1候補手。"""

    move: tuple[int, int]
    child: BitPosition
    turn: str
    kind: Literal['normal', 'opponent_pass', 'terminal']
    target: int


@dataclass(frozen=True)
class PreparedPosition:
    """教師候補手を事前展開した1局面。"""

    position: CandidatePosition
    split: str
    actions: tuple[PreparedAction, ...]
    best_target: int


def load_validation(limit: int = 2211) -> tuple[tuple[CandidatePosition, ...], int]:
    """保護対局除外済みの validation 候補手データを固定順で読む。"""
    if sha256_file(DB_PATH) != DB_SHA256:
        raise ValueError('database_sha256_mismatch')
    if sha256_file(PROTECTED_PATH) != PROTECTED_SHA256:
        raise ValueError('protected_games_sha256_mismatch')
    protected = frozenset(json.loads(PROTECTED_PATH.read_bytes())['protected_games'])
    return read_candidates(DB_PATH, DB_SHA256, protected, 'validation', limit)


def prepare_positions(
    positions: Sequence[CandidatePosition],
) -> tuple[PreparedPosition, ...]:
    """全候補手の子局面と教師値を決定的な順序で事前展開する。"""
    prepared: list[PreparedPosition] = []
    for item in positions:
        board = item.example.board
        targets = dict(item.candidates)
        actions: list[PreparedAction] = []
        for move in board.legal_moves('B'):
            if move not in targets:
                raise ValueError('teacher_move_missing')
            child = board.play('B', move)
            if child.legal_mask('W'):
                kind: Literal['normal', 'opponent_pass', 'terminal'] = 'normal'
                turn = 'W'
            elif child.legal_mask('B'):
                kind = 'opponent_pass'
                turn = 'B'
            else:
                kind = 'terminal'
                turn = 'B'
            actions.append(PreparedAction(move, child, turn, kind, targets[move]))
        prepared.append(
            PreparedPosition(
                item,
                split_name(item.example.game),
                tuple(actions),
                max(targets.values()),
            )
        )
    return tuple(prepared)


def _evaluate_action(evaluator: CandidateEvaluator, action: PreparedAction) -> float:
    """候補手の手番視点評価値を返す。"""
    if action.kind == 'terminal':
        return float(action.child.disc_difference('B'))
    return evaluator.stone(action.child, action.turn)


class _MetricBucket:
    """教師指標の逐次集計。"""

    def __init__(self) -> None:
        self.errors: list[float] = []
        self.regrets: list[float] = []
        self.top1_hits = 0
        self.positions = 0
        self.actions = 0

    def add(
        self,
        values: Sequence[float],
        targets: Sequence[int],
        best_target: int,
    ) -> None:
        """1局面分の予測値と教師値から誤差・regret・top1を加算する。"""
        selected = 0
        best_value = values[0]
        for index, value in enumerate(values):
            error = value - targets[index]
            self.errors.append(error)
            self.actions += 1
            if value > best_value:
                best_value = value
                selected = index
        self.regrets.append(float(best_target - targets[selected]))
        if targets[selected] == best_target:
            self.top1_hits += 1
        self.positions += 1

    def result(self) -> dict[str, object]:
        """集計結果を JSON 化可能な辞書で返す。"""
        count = len(self.errors)
        if count == 0 or not self.regrets:
            return {
                'positions': 0,
                'actions': 0,
                'rmse': None,
                'mae': None,
                'max_abs_error': None,
                'mean_error': None,
                'regret': None,
                'top1_accuracy': None,
            }
        abs_errors = [abs(value) for value in self.errors]
        sorted_abs = sorted(abs_errors)

        def percentile(fraction: float) -> float:
            index = min(len(sorted_abs) - 1, int(fraction * (len(sorted_abs) - 1)))
            return sorted_abs[index]

        return {
            'positions': self.positions,
            'actions': count,
            'rmse': math.sqrt(sum(value * value for value in self.errors) / count),
            'mae': sum(abs_errors) / count,
            'max_abs_error': max(abs_errors),
            'mean_error': sum(self.errors) / count,
            'abs_error_p50': percentile(0.50),
            'abs_error_p95': percentile(0.95),
            'abs_error_p99': percentile(0.99),
            'regret': sum(self.regrets) / len(self.regrets),
            'top1_accuracy': self.top1_hits / len(self.regrets),
        }


def teacher_metrics(
    evaluator: CandidateEvaluator,
    prepared: Sequence[PreparedPosition],
    *,
    splits: Sequence[str] = ('all', 'tune', 'holdout_validation'),
) -> dict[str, dict[str, object]]:
    """候補評価器の教師候補手指標を指定分割ごとに集計する。"""
    requested = tuple(dict.fromkeys(splits))
    valid = {'all', 'tune', 'holdout_validation'}
    if any(name not in valid for name in requested):
        raise ValueError('unknown_teacher_metric_split')
    buckets = {name: _MetricBucket() for name in requested}
    for prepared_position in prepared:
        applicable = [
            name for name in requested if name == 'all' or name == prepared_position.split
        ]
        if not applicable:
            continue
        values = [_evaluate_action(evaluator, action) for action in prepared_position.actions]
        targets = [action.target for action in prepared_position.actions]
        for name in applicable:
            buckets[name].add(values, targets, prepared_position.best_target)
    return {
        name: {
            'positions': bucket.positions,
            'actions': bucket.actions,
            'rmse': bucket.result()['rmse'],
            'mae': bucket.result()['mae'],
            'max_abs_error': bucket.result()['max_abs_error'],
            'mean_error': bucket.result()['mean_error'],
            'abs_error_p50': bucket.result()['abs_error_p50'],
            'abs_error_p95': bucket.result()['abs_error_p95'],
            'abs_error_p99': bucket.result()['abs_error_p99'],
            'regret': bucket.result()['regret'],
            'top1_accuracy': bucket.result()['top1_accuracy'],
        }
        for name, bucket in buckets.items()
    }


def exactness_check(
    reference: CandidateEvaluator,
    candidate: CandidateEvaluator,
    boards: Sequence[tuple[BitPosition, str]],
) -> dict[str, object]:
    """両手番・葉/マスク付き呼出しで評価値の完全一致を確認する。"""
    leaf_mismatches = 0
    masked_mismatches = 0
    total = 0
    first_mismatch: dict[str, object] | None = None
    for board, turn in boards:
        ref_leaf = reference.leaf(board, turn)
        got_leaf = candidate.leaf(board, turn)
        ref_masked = reference.masked(board, turn, board.legal_mask(turn))
        got_masked = candidate.masked(board, turn, board.legal_mask(turn))
        total += 1
        if got_leaf != ref_leaf or got_masked != ref_masked:
            if got_leaf != ref_leaf:
                leaf_mismatches += 1
            if got_masked != ref_masked:
                masked_mismatches += 1
            if first_mismatch is None:
                first_mismatch = {
                    'black': board.black,
                    'white': board.white,
                    'turn': turn,
                    'leaf': [ref_leaf, got_leaf],
                    'masked': [ref_masked, got_masked],
                }
    return {
        'cases': total,
        'exact_match': leaf_mismatches == 0 and masked_mismatches == 0,
        'leaf_mismatches': leaf_mismatches,
        'masked_mismatches': masked_mismatches,
        'first_mismatch': first_mismatch,
    }


def synthetic_boards(count: int = 2048, seed: int = 20261227) -> list[BitPosition]:
    """固定 seed のランダム自己対局から重複なしの合成盤面を生成する。"""
    rng = random.Random(seed)
    result: list[BitPosition] = []
    seen: set[tuple[int, int]] = set()
    while len(result) < count:
        board = BitPosition.from_rows(referee.INITIAL_ROWS)
        turn = 'B'
        while len(result) < count:
            key = (board.black, board.white)
            if key not in seen:
                seen.add(key)
                result.append(board)
            moves = board.legal_moves(turn)
            if not moves:
                other = 'W' if turn == 'B' else 'B'
                if board.legal_moves(other):
                    turn = other
                    moves = board.legal_moves(turn)
                else:
                    break
            move = moves[rng.randrange(len(moves))]
            board = board.play(turn, move)
            turn = 'W' if turn == 'B' else 'B'
    return result


def trajectory_steps(
    seed: int = 20261227, games: int = 4
) -> list[tuple[BitPosition, BitPosition, str, str]]:
    """固定 seed のランダム対局から連続する親子局面を抽出する。"""
    rng = random.Random(seed)
    steps: list[tuple[BitPosition, BitPosition, str, str]] = []
    for _ in range(games):
        board = BitPosition.from_rows(referee.INITIAL_ROWS)
        turn = 'B'
        for _ply in range(128):
            moves = board.legal_moves(turn)
            if not moves:
                other = 'W' if turn == 'B' else 'B'
                if not board.legal_moves(other):
                    break
                turn = other
                moves = board.legal_moves(turn)
            move = moves[rng.randrange(len(moves))]
            child = board.play(turn, move)
            child_turn = 'W' if turn == 'B' else 'B'
            if not child.legal_mask(child_turn):
                if child.legal_mask(turn):
                    child_turn = turn
                else:
                    break
            steps.append((board, child, turn, child_turn))
            board = child
            turn = child_turn
    return steps


def measure_eval_cost(
    evaluators: Sequence[CandidateEvaluator],
    positions: Sequence[CandidatePosition],
    *,
    repeats: int = 25,
    rounds: int = 3,
) -> dict[str, dict[str, object]]:
    """val_200 先頭200局面で各25回×3ラウンド交互順の µs/eval を測る。"""
    boards = [(p.example.board, 'B', p.example.board.legal_mask('B')) for p in positions]
    result: dict[str, dict[str, object]] = {}
    for evaluator in evaluators:
        for board, turn, mask in boards[:20]:
            evaluator.masked(board, turn, mask)
            evaluator.leaf(board, turn)
    per_round: dict[str, dict[str, list[float]]] = {
        evaluator.candidate_id: {'masked': [], 'leaf': []} for evaluator in evaluators
    }
    for round_index in range(rounds):
        order = list(evaluators)
        if round_index % 2 == 1:
            order.reverse()
        for evaluator in order:
            started = perf_counter()
            for _ in range(repeats):
                for board, turn, mask in boards:
                    evaluator.masked(board, turn, mask)
            masked_us = (perf_counter() - started) / (repeats * len(boards)) * 1_000_000
            started = perf_counter()
            for _ in range(repeats):
                for board, turn, _mask in boards:
                    evaluator.leaf(board, turn)
            leaf_us = (perf_counter() - started) / (repeats * len(boards)) * 1_000_000
            per_round[evaluator.candidate_id]['masked'].append(masked_us)
            per_round[evaluator.candidate_id]['leaf'].append(leaf_us)
    for evaluator in evaluators:
        data = per_round[evaluator.candidate_id]
        result[evaluator.candidate_id] = {
            **evaluator.metadata(),
            'positions': len(boards),
            'repeats': repeats,
            'rounds': rounds,
            'round_orders': 'forward,reverse,forward',
            'masked_us_per_eval_rounds': data['masked'],
            'masked_us_per_eval_median': float(statistics.median(data['masked'])),
            'leaf_us_per_eval_rounds': data['leaf'],
            'leaf_us_per_eval_median': float(statistics.median(data['leaf'])),
        }
    return result


def _legal_rows(rows: ai_engine.BoardRows, color: str) -> ai_engine.LegalMoves:
    return tuple(referee.legal_moves(rows, color))


def _apply_rows(rows: ai_engine.BoardRows, color: str, move: ai_engine.Move) -> ai_engine.BoardRows:
    return tuple(referee.apply_move(rows, color, move))


def search_once(
    rows: ai_engine.BoardRows,
    color: str,
    moves: ai_engine.LegalMoves,
    evaluator: CandidateEvaluator,
    *,
    policy: timed_search.ResponsePolicy,
    limit_ns: int | None,
    tt: TTParameters,
    tt_stats: ai_engine.TTDiagnostics | None = None,
    iterations: list[timed_search.Iteration] | None = None,
    move_ordering: str = 'adap-d3-ekh-m1',
) -> tuple[timed_search.TimedResult, int]:
    """1局面を指定評価器・TT 条件で探索し、結果と内部探索経過 ns を返す。"""
    started = perf_counter()
    result = timed_search.search_iterative(
        rows,
        color,
        moves,
        _legal_rows,
        _apply_rows,
        command_received_ns=int(started * 1_000_000_000),
        policy=policy,
        limit_ns=limit_ns,
        clock=lambda: int(perf_counter() * 1_000_000_000),
        move_ordering=move_ordering,
        board_backend='bitboard',
        bitboard_evaluator=evaluator.leaf,
        speed_options=S5_EVAL_OPTIONS,
        masked_bitboard_evaluator=evaluator.masked,
        tt_stats=tt_stats,
        iterations=iterations,
        **tt.kwargs(),
    )
    elapsed_ns = int((perf_counter() - started) * 1_000_000_000)
    return result, elapsed_ns


def _stage_bucket(stones: int) -> str:
    if stones <= 24:
        return 'early'
    if stones <= 44:
        return 'mid'
    return 'late'


def _sum_tt(
    stats_list: Sequence[ai_engine.TTDiagnostics],
    capacity: int,
) -> dict[str, object]:
    if not stats_list:
        return {}
    totals: dict[str, int] = {}
    for stats in stats_list:
        raw = asdict(stats)
        for key, value in raw.items():
            if isinstance(value, int):
                totals[key] = totals.get(key, 0) + value
            elif key == 'peak_entries':
                totals[key] = max(totals.get(key, 0), int(value))
    peak = max((int(item.peak_entries) for item in stats_list), default=0)
    totals['peak_entries'] = peak
    totals['capacity'] = capacity
    return cast(dict[str, object], totals)


def run_search_suite(
    evaluator: CandidateEvaluator,
    positions: Sequence[CandidatePosition],
    *,
    policy: timed_search.ResponsePolicy,
    limit_ns: int | None,
    tt: TTParameters,
    target_ns: int | None = None,
    move_ordering: str = 'adap-d3-ekh-m1',
    per_position: bool = False,
) -> dict[str, Any]:
    """指定局面群で探索を実行し、regret・top1・深度・NPS・TT 統計を集計する。"""
    target = target_ns if target_ns is not None else policy.target_ns
    total_nodes = 0
    total_leaves = 0
    total_elapsed_ns = 0
    max_elapsed_ns = 0
    depths: list[int] = []
    regrets: list[float] = []
    top1_hits = 0
    timeouts_target = 0
    timeouts_limit = 0
    tt_stats_list: list[ai_engine.TTDiagnostics] = []
    by_stage: dict[str, dict[str, list[float]]] = {
        'early': {'regret': [], 'top1': [], 'depth': [], 'nodes': []},
        'mid': {'regret': [], 'top1': [], 'depth': [], 'nodes': []},
        'late': {'regret': [], 'top1': [], 'depth': [], 'nodes': []},
    }
    selection: list[list[object]] = []
    per_position_rows: list[dict[str, object]] = []

    for item_index, item in enumerate(positions):
        board = item.example.board
        rows = board.to_rows()
        moves = _legal_rows(rows, 'B')
        scores = {move: value for move, value in item.candidates}
        best_score = max(scores.values())
        stones = (board.black | board.white).bit_count()
        bucket = _stage_bucket(stones)
        stats = ai_engine.TTDiagnostics(capacity=tt.capacity) if tt.capacity else None
        res, elapsed_ns = search_once(
            rows,
            'B',
            moves,
            evaluator,
            policy=policy,
            limit_ns=limit_ns,
            tt=tt,
            tt_stats=stats,
            move_ordering=move_ordering,
        )
        if stats is not None:
            tt_stats_list.append(stats)
        if elapsed_ns > target:
            timeouts_target += 1
        if limit_ns is not None and elapsed_ns > limit_ns:
            timeouts_limit += 1
        if elapsed_ns > max_elapsed_ns:
            max_elapsed_ns = elapsed_ns
        selected = res.move
        if selected is None or selected not in scores:
            raise ValueError(f'illegal_or_empty_move: {selected}')
        selected_score = scores[selected]
        regret = float(best_score - selected_score)
        hit = 1.0 if selected_score == best_score else 0.0
        total_nodes += res.nodes
        total_leaves += res.leaves
        total_elapsed_ns += elapsed_ns
        depths.append(res.completed_depth)
        regrets.append(regret)
        top1_hits += int(hit)
        selection.append([list(selected), res.value, res.completed_depth, regret])
        if per_position:
            per_position_rows.append(
                {
                    'index': item_index,
                    'elapsed_ns': elapsed_ns,
                    'nodes': res.nodes,
                    'leaves': res.leaves,
                    'completed_depth': res.completed_depth,
                    'regret': regret,
                    'value': res.value,
                    'move': list(selected),
                }
            )
        by_stage[bucket]['regret'].append(regret)
        by_stage[bucket]['top1'].append(hit)
        by_stage[bucket]['depth'].append(float(res.completed_depth))
        by_stage[bucket]['nodes'].append(float(res.nodes))

    elapsed_s = total_elapsed_ns / 1_000_000_000
    stage_summary = {
        key: {
            'positions': len(value['regret']),
            'regret': sum(value['regret']) / len(value['regret']) if value['regret'] else 0.0,
            'top1': sum(value['top1']) / len(value['top1']) if value['top1'] else 0.0,
            'mean_depth': sum(value['depth']) / len(value['depth']) if value['depth'] else 0.0,
            'mean_nodes': sum(value['nodes']) / len(value['nodes']) if value['nodes'] else 0.0,
        }
        for key, value in by_stage.items()
    }
    return {
        **evaluator.metadata(),
        'tt': {'name': tt.name, **tt.kwargs()},
        'move_ordering': move_ordering,
        'positions': len(positions),
        'total_elapsed_seconds': elapsed_s,
        'mean_elapsed_ms': (total_elapsed_ns / len(positions)) / 1_000_000,
        'max_elapsed_ms': max_elapsed_ns / 1_000_000,
        'timeouts_over_target': timeouts_target,
        'timeouts_over_limit': timeouts_limit,
        'total_nodes': total_nodes,
        'total_leaves': total_leaves,
        'nps': total_nodes / elapsed_s if elapsed_s > 0 else 0.0,
        'mean_depth': sum(depths) / len(depths),
        'min_depth': min(depths),
        'max_depth': max(depths),
        'depth_histogram': {str(depth): depths.count(depth) for depth in sorted(set(depths))},
        'regret': sum(regrets) / len(regrets),
        'top1_accuracy': top1_hits / len(positions),
        'by_stage': stage_summary,
        'selection': selection,
        'selection_sha256': canonical_digest(selection),
        'tt_stats': _sum_tt(tt_stats_list, tt.capacity) if tt_stats_list else None,
        'peak_working_set_bytes': peak_working_set_bytes(),
        **({'per_position': per_position_rows} if per_position else {}),
    }


def run_paired_search_suites(
    tasks: Sequence[tuple[str, CandidateEvaluator, TTParameters, str]],
    positions: Sequence[CandidatePosition],
    *,
    policy: timed_search.ResponsePolicy,
    limit_ns: int | None,
    target_ns: int | None = None,
) -> dict[str, Any]:
    """複数条件を局面ごとに巡回順で交互実行し、時間ドリフトを抑えて集計する。

    各局面で全条件を1回ずつ実行し、開始条件の順序を局面番号に応じて
    巡回させる。返す `results` は条件ラベルごとに `run_search_suite` と
    同じ集計形式を持つ。
    """
    if not tasks:
        raise ValueError('paired_tasks_required')
    labels = [task[0] for task in tasks]
    if len(set(labels)) != len(labels):
        raise ValueError('paired_task_labels_must_be_unique')
    target = target_ns if target_ns is not None else policy.target_ns
    state: dict[str, dict[str, Any]] = {}
    for label, _evaluator, tt, _ordering in tasks:
        state[label] = {
            'total_nodes': 0,
            'total_leaves': 0,
            'total_elapsed_ns': 0,
            'max_elapsed_ns': 0,
            'depths': [],
            'regrets': [],
            'top1_hits': 0,
            'timeouts_target': 0,
            'timeouts_limit': 0,
            'tt_stats_list': [],
            'selection': [],
            'per_position': [],
            'by_stage': {
                'early': {'regret': [], 'top1': [], 'depth': [], 'nodes': []},
                'mid': {'regret': [], 'top1': [], 'depth': [], 'nodes': []},
                'late': {'regret': [], 'top1': [], 'depth': [], 'nodes': []},
            },
        }
    orders: list[list[str]] = []
    for item_index, item in enumerate(positions):
        board = item.example.board
        rows = board.to_rows()
        moves = _legal_rows(rows, 'B')
        scores = {move: value for move, value in item.candidates}
        best_score = max(scores.values())
        stones = (board.black | board.white).bit_count()
        bucket = _stage_bucket(stones)
        order = [(item_index + offset) % len(tasks) for offset in range(len(tasks))]
        orders.append([labels[index] for index in order])
        for task_index in order:
            label, evaluator, tt, ordering = tasks[task_index]
            cell = state[label]
            stats = ai_engine.TTDiagnostics(capacity=tt.capacity) if tt.capacity else None
            res, elapsed_ns = search_once(
                rows,
                'B',
                moves,
                evaluator,
                policy=policy,
                limit_ns=limit_ns,
                tt=tt,
                tt_stats=stats,
                move_ordering=ordering,
            )
            if stats is not None:
                cell['tt_stats_list'].append(stats)
            if elapsed_ns > target:
                cell['timeouts_target'] += 1
            if limit_ns is not None and elapsed_ns > limit_ns:
                cell['timeouts_limit'] += 1
            cell['max_elapsed_ns'] = max(int(cell['max_elapsed_ns']), elapsed_ns)
            selected = res.move
            if selected is None or selected not in scores:
                raise ValueError(f'illegal_or_empty_move: {selected}')
            selected_score = scores[selected]
            regret = float(best_score - selected_score)
            hit = 1.0 if selected_score == best_score else 0.0
            cell['total_nodes'] += res.nodes
            cell['total_leaves'] += res.leaves
            cell['total_elapsed_ns'] += elapsed_ns
            cell['depths'].append(res.completed_depth)
            cell['regrets'].append(regret)
            cell['top1_hits'] += int(hit)
            cell['selection'].append([list(selected), res.value, res.completed_depth, regret])
            cell['per_position'].append(
                {
                    'index': item_index,
                    'elapsed_ns': elapsed_ns,
                    'nodes': res.nodes,
                    'leaves': res.leaves,
                    'completed_depth': res.completed_depth,
                    'regret': regret,
                    'value': res.value,
                    'move': list(selected),
                }
            )
            cell['by_stage'][bucket]['regret'].append(regret)
            cell['by_stage'][bucket]['top1'].append(hit)
            cell['by_stage'][bucket]['depth'].append(float(res.completed_depth))
            cell['by_stage'][bucket]['nodes'].append(float(res.nodes))

    results: dict[str, Any] = {}
    for label, evaluator, tt, ordering in tasks:
        cell = state[label]
        depths = cast(list[int], cell['depths'])
        regrets = cast(list[float], cell['regrets'])
        total_elapsed_ns = int(cell['total_elapsed_ns'])
        elapsed_s = total_elapsed_ns / 1_000_000_000
        by_stage_raw = cast(dict[str, dict[str, list[float]]], cell['by_stage'])
        stage_summary = {
            key: {
                'positions': len(value['regret']),
                'regret': sum(value['regret']) / len(value['regret']) if value['regret'] else 0.0,
                'top1': sum(value['top1']) / len(value['top1']) if value['top1'] else 0.0,
                'mean_depth': sum(value['depth']) / len(value['depth']) if value['depth'] else 0.0,
                'mean_nodes': sum(value['nodes']) / len(value['nodes']) if value['nodes'] else 0.0,
            }
            for key, value in by_stage_raw.items()
        }
        selection = cast(list[list[object]], cell['selection'])
        results[label] = {
            **evaluator.metadata(),
            'tt': {'name': tt.name, **tt.kwargs()},
            'move_ordering': ordering,
            'positions': len(positions),
            'total_elapsed_seconds': elapsed_s,
            'mean_elapsed_ms': (total_elapsed_ns / len(positions)) / 1_000_000,
            'max_elapsed_ms': int(cell['max_elapsed_ns']) / 1_000_000,
            'timeouts_over_target': int(cell['timeouts_target']),
            'timeouts_over_limit': int(cell['timeouts_limit']),
            'total_nodes': int(cell['total_nodes']),
            'total_leaves': int(cell['total_leaves']),
            'nps': int(cell['total_nodes']) / elapsed_s if elapsed_s > 0 else 0.0,
            'mean_depth': sum(depths) / len(depths),
            'min_depth': min(depths),
            'max_depth': max(depths),
            'depth_histogram': {str(depth): depths.count(depth) for depth in sorted(set(depths))},
            'regret': sum(regrets) / len(regrets),
            'top1_accuracy': int(cell['top1_hits']) / len(positions),
            'by_stage': stage_summary,
            'selection': selection,
            'selection_sha256': canonical_digest(selection),
            'tt_stats': (
                _sum_tt(cast(list[ai_engine.TTDiagnostics], cell['tt_stats_list']), tt.capacity)
                if cell['tt_stats_list']
                else None
            ),
            'peak_working_set_bytes': peak_working_set_bytes(),
            'per_position': cell['per_position'],
        }
    return {
        'labels': labels,
        'execution_order_by_position': orders,
        'results': results,
    }


def d4_policy() -> timed_search.ResponsePolicy:
    """Stage B/C/D 固定 D4 の ResponsePolicy を返す。"""
    return timed_search.ResponsePolicy(
        target_ns=9_500_000_000,
        new_depth_margin_ns=200_000_000,
        stop_margin_ns=100_000_000,
        max_depth=4,
    )


def d6_policy() -> timed_search.ResponsePolicy:
    """Stage B/C/D 固定 D6 の ResponsePolicy を返す。"""
    return timed_search.ResponsePolicy(
        target_ns=9_500_000_000,
        new_depth_margin_ns=200_000_000,
        stop_margin_ns=100_000_000,
        max_depth=6,
    )


def time65_policy() -> timed_search.ResponsePolicy:
    """6.5秒 anytime 条件の ResponsePolicy を返す。"""
    return timed_search.ResponsePolicy(
        target_ns=7_000_000_000,
        new_depth_margin_ns=1_000_000_000,
        stop_margin_ns=500_000_000,
        max_depth=6,
        research_depth='time',
    )


def time90_policy() -> timed_search.ResponsePolicy:
    """9.0秒 anytime 条件の ResponsePolicy を返す。"""
    return timed_search.ResponsePolicy(
        target_ns=9_500_000_000,
        new_depth_margin_ns=1_000_000_000,
        stop_margin_ns=500_000_000,
        max_depth=6,
        research_depth='time',
    )


def run_ga_regression(
    evaluator: CandidateEvaluator,
    tt: TTParameters,
    move_ordering: str = 'adap-d3-ekh-m1',
) -> dict[str, Any]:
    """Game Analysis 回帰ベンチマーク（56局面）を6.5秒探索で検証する。"""
    if sha256_file(GA_PATH) != GA_SHA256:
        raise ValueError('ga_benchmark_hash_mismatch')
    raw = json.loads(GA_PATH.read_bytes())
    entries = cast(list[dict[str, Any]], raw['entries'])
    policy = time65_policy()
    total_nodes = 0
    total_ns = 0
    max_elapsed_ns = 0
    depths: list[int] = []
    played_matches = 0
    exact_checked = 0
    exact_optimal = 0
    timeouts_target = 0
    timeouts_limit = 0
    tt_stats_list: list[ai_engine.TTDiagnostics] = []
    for entry in entries:
        rows = tuple(str(r) for r in entry['board'])
        turn = str(entry['turn'])
        moves = _legal_rows(rows, turn)
        stats = ai_engine.TTDiagnostics(capacity=tt.capacity) if tt.capacity else None
        res, elapsed_ns = search_once(
            rows,
            turn,
            moves,
            evaluator,
            policy=policy,
            limit_ns=6_500_000_000,
            tt=tt,
            tt_stats=stats,
            move_ordering=move_ordering,
        )
        if stats is not None:
            tt_stats_list.append(stats)
        if elapsed_ns > policy.target_ns:
            timeouts_target += 1
        if elapsed_ns > 6_500_000_000:
            timeouts_limit += 1
        total_nodes += res.nodes
        total_ns += elapsed_ns
        max_elapsed_ns = max(max_elapsed_ns, elapsed_ns)
        depths.append(res.completed_depth)
        pm = entry.get('played_move')
        if isinstance(pm, list) and len(pm) == 2 and res.move == (pm[0], pm[1]):
            played_matches += 1
        ex = entry.get('exact', {})
        if isinstance(ex, dict) and ex.get('status') == 'complete' and res.move is not None:
            exact_checked += 1
            best_mvs = {tuple(int(x) for x in m.split()) for m in ex.get('best_moves', ())}
            if res.move in best_mvs:
                exact_optimal += 1
    elapsed_s = total_ns / 1_000_000_000
    return {
        **evaluator.metadata(),
        'tt': {'name': tt.name, **tt.kwargs()},
        'positions': len(entries),
        'timeouts_over_target': timeouts_target,
        'timeouts_over_limit': timeouts_limit,
        'total_elapsed_seconds': elapsed_s,
        'mean_elapsed_ms': total_ns / len(entries) / 1_000_000,
        'max_elapsed_ms': max_elapsed_ns / 1_000_000,
        'mean_depth': sum(depths) / len(depths),
        'depth_histogram': {str(d): depths.count(d) for d in sorted(set(depths))},
        'nps': total_nodes / elapsed_s if elapsed_s > 0 else 0.0,
        'played_move_match_rate': played_matches / len(entries),
        'exact_checked': exact_checked,
        'exact_optimal_rate': exact_optimal / exact_checked if exact_checked else None,
        'tt_stats': _sum_tt(tt_stats_list, tt.capacity) if tt_stats_list else None,
        'peak_working_set_bytes': peak_working_set_bytes(),
    }


def run_endgame_oracle(
    evaluator: CandidateEvaluator,
    positions: Sequence[CandidatePosition],
    tt: TTParameters,
    move_ordering: str = 'adap-d3-ekh-m1',
) -> dict[str, Any]:
    """空き8以下の局面で完全読みoracleと探索手の一致・regretを確認する。"""
    from tools.search_quality import exact_endgame

    endgame = [
        item
        for item in positions
        if 64 - (item.example.board.black | item.example.board.white).bit_count() <= 8
    ]
    if not endgame:
        return {'positions': 0}
    policy = time65_policy()
    regrets: list[float] = []
    optimal_hits = 0
    timeouts_target = 0
    for item in endgame:
        rows = item.example.board.to_rows()
        moves = _legal_rows(rows, 'B')
        oracle = exact_endgame(rows, 'B', max_empties=8)
        oracle_vals = oracle['move_values']
        best_val = max(oracle_vals.values())
        res, elapsed_ns = search_once(
            rows,
            'B',
            moves,
            evaluator,
            policy=policy,
            limit_ns=6_500_000_000,
            tt=tt,
            move_ordering=move_ordering,
        )
        if elapsed_ns > policy.target_ns:
            timeouts_target += 1
        if res.move is None:
            raise ValueError('oracle_search_empty_move')
        sel_val = oracle_vals[f'{res.move[0]} {res.move[1]}']
        regrets.append(float(best_val - sel_val))
        if sel_val == best_val:
            optimal_hits += 1
    return {
        **evaluator.metadata(),
        'tt': {'name': tt.name, **tt.kwargs()},
        'positions': len(endgame),
        'oracle_regret': sum(regrets) / len(regrets),
        'oracle_top1': optimal_hits / len(endgame),
        'timeouts_over_target': timeouts_target,
    }


_INVENTORY_EXCLUDED = frozenset(
    {
        'inventory.json',
        'state.json',
        'events.jsonl',
        'pending.json',
        'worker-exit.json',
    }
)


def _inventory_excluded(path: Path, root: Path) -> bool:
    """実行制御・監視用の可変ファイルを inventory から除外する。"""
    if path.name in _INVENTORY_EXCLUDED or path.suffix == '.lock' or path.suffix == '.log':
        return True
    relative = path.relative_to(root).as_posix()
    return relative.startswith('__pycache__/')


def write_inventory(root: Path) -> dict[str, object]:
    """root 配下の証拠ファイルの SHA-256 を保存する。

    lease ロック・監視状態・ログなど実行中に更新される制御ファイルは
    inventory の対象外とし、後から変わらないチェックポイントと集計だけを
    対象にする。
    """
    files: dict[str, str] = {}
    for path in sorted(root.rglob('*')):
        if not path.is_file() or _inventory_excluded(path, root):
            continue
        files[path.relative_to(root).as_posix()] = sha256_file(path)
    payload: dict[str, object] = {
        'experiment': EXPERIMENT_ID,
        'utc': datetime.now(timezone.utc).isoformat(),
        'root': str(root),
        'files': files,
        'file_count': len(files),
        'combined_sha256': canonical_digest(files),
    }
    replace_json(root / 'inventory.json', payload)
    return payload


def launch_detached(
    module: str,
    root: Path,
    stage_id: str,
    extra_args: Sequence[str] = (),
) -> dict[str, object]:
    """既存 child ヘルパーで Stage の run を detached 起動し、起動情報を保存する。"""
    root.mkdir(parents=True, exist_ok=True)
    with lease(root / 'launch.lock'), lease(root / 'worker.lock'):
        state_path = root / 'state.json'
        if state_path.is_file():
            state = json.loads(state_path.read_bytes())
            pid = int(state['pid'])
            if identity(pid) is not None:
                raise RuntimeError(f'stage_already_running: pid={pid}')
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        log_path = root / f'worker-{stamp}-{os.getpid()}.log'
        command = [sys.executable, '-B', '-m', module, 'run', str(root), *extra_args]
        handle = child(command, ROOT, log_path, detached=True)
        info: dict[str, object] = {
            'experiment': stage_id,
            'pid': handle.pid,
            'identity': identity(handle.pid),
            'log_file': str(log_path),
            'argv': command,
            'cwd': str(ROOT),
            'utc': datetime.now(timezone.utc).isoformat(),
        }
        replace_json(root / 'pending.json', info)
        return info


def run_stage_main(
    root: Path,
    stage_id: str,
    runner: Callable[[], None],
) -> None:
    """launch.lock の解放を待って worker.lock 下で runner を実行し、終了を記録する。"""
    root.mkdir(parents=True, exist_ok=True)
    for attempt in range(100):
        try:
            with lease(root / 'launch.lock'):
                break
        except Busy:
            if attempt == 99:
                raise
            sleep(0.05)
    status = 'failed'
    error: str | None = None
    with lease(root / 'worker.lock'):
        try:
            runner()
            status = 'complete'
        except BaseException as failure:
            error = f'{type(failure).__name__}: {failure}'
            raise
        finally:
            replace_json(
                root / 'worker-exit.json',
                {
                    'experiment': stage_id,
                    'pid': os.getpid(),
                    'utc': datetime.now(timezone.utc).isoformat(),
                    'status': status,
                    'error': error,
                },
            )


def status_payload(root: Path) -> dict[str, object]:
    """state.json と生存確認を返す。"""
    state_path = root / 'state.json'
    if not state_path.is_file():
        return {'status': 'not_started'}
    state = json.loads(state_path.read_bytes())
    pid = int(state['pid'])
    return {**state, 'alive': identity(pid) is not None}
