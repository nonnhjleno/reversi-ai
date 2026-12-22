"""教師ラベルに対し、特徴と局面段階の異なるRidge評価器を比較する。"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path
from time import perf_counter_ns
from typing import NamedTuple

import numpy as np
from numpy.typing import NDArray

from reversi_player import manual_evaluation
from reversi_player.bitboard import BitPosition
from reversi_player.eval_1_model import _SCALE, features
from tools.phase11_train import _metrics

_F64 = NDArray[np.float64]
_I64 = NDArray[np.int64]
_ALPHAS = (0.001, 0.01, 0.1, 1.0)
_CUTS = ((32, 46), (36, 50), (40, 54))
_ANCHORS = ((25, 37, 54), (29, 43, 57), (32, 47, 57))
_FULL = tuple(range(12))
_CORE = (*range(7), 11)
_SMALL = ((0, 1, 2, 3, 4, 7, 11), (0, 1, 2, 4, 5, 6, 11), _CORE)
_NSTONES = np.arange(65, dtype=np.int64)


class Data(NamedTuple):
    """盤面の特徴量と手番基準の同一尺度の教師値を保持する。"""

    x: _F64
    stones: _I64
    y: _F64
    games: list[str]


class Fit(NamedTuple):
    """検証誤差と、占有石数ごとの予測係数を保持する。"""

    rmse: float
    alpha: float
    columns: tuple[int, ...]
    boundaries: tuple[int, ...]
    weights: _F64


def _load(db: sqlite3.Connection, split: str, level: int) -> Data:
    """バッチ学習用にラベルつき局面の特徴量を一度だけ抽出する。"""
    rows = db.execute(
        'SELECT a,b,value,game FROM position JOIN label USING(id) '
        'WHERE split=? AND level=? AND rank=0 ORDER BY game,ply',
        (split, level),
    ).fetchall()
    if not rows:
        raise ValueError(f'no labels: {split}, level {level}')
    boards = [BitPosition(int(a, 16), int(b, 16)) for a, b, _, _ in rows]
    return Data(
        np.array([features(board, 'B') for board in boards], dtype=np.float64),
        np.array([(board.black | board.white).bit_count() for board in boards], dtype=np.int64),
        np.array([score for _, _, score, _ in rows], dtype=np.float64),
        [game for _, _, _, game in rows],
    )


def _basis(stones: _I64, mode: str, boundaries: tuple[int, ...]) -> _F64:
    """全局面共通、段階ごと、段階間補間の基底を作る。"""
    if mode == 'global':
        return np.ones((len(stones), 1))
    if mode == 'step':
        phase = np.searchsorted(boundaries, stones, side='right')
        return np.eye(len(boundaries) + 1)[phase]
    return np.stack(
        [np.interp(stones, boundaries, weight) for weight in np.eye(len(boundaries))], axis=1
    )


def _solve(x: _F64, target: _F64, alpha: float) -> _F64:
    """学習集合のRMSで列を標準化し、ゼロ列も含めてRidgeを解く。"""
    scale = np.sqrt(np.mean(x**2, axis=0))
    scale[scale == 0] = 1.0
    z = x / scale
    return np.asarray(
        np.linalg.solve(z.T @ z + alpha * len(z) * np.eye(z.shape[1]), z.T @ target) / scale,
        dtype=np.float64,
    )


def _predict(data: Data, weights: _F64) -> _F64:
    """固定小数点にした推論係数で局面ごとの予測を返す。"""
    return np.clip(np.sum(weights[data.stones] * data.x, axis=1, dtype=np.float64), -64.0, 64.0)


def _select(
    train: Data,
    val: Data,
    mode: str,
    schemas: tuple[tuple[int, ...], ...],
    boundaries: tuple[tuple[int, ...], ...],
) -> Fit:
    """検証RMSEを最小にする設定を選び、整数化誤差も比較に含める。"""
    fits = []
    for cuts in boundaries:
        train_basis = _basis(train.stones, mode, cuts)
        all_basis = _basis(_NSTONES, mode, cuts)
        for columns in schemas:
            design = (train_basis[:, :, None] * train.x[:, columns][:, None, :]).reshape(
                len(train.y), -1
            )
            for alpha in _ALPHAS:
                coefs = _solve(design, train.y, alpha).reshape(train_basis.shape[1], -1)
                weights = np.zeros((65, len(_FULL)))
                weights[:, columns] = np.rint((all_basis @ coefs) * _SCALE) / _SCALE
                error = float(np.sqrt(np.mean((_predict(val, weights) - val.y) ** 2)))
                fits.append(Fit(error, alpha, columns, cuts, weights))
    return min(fits, key=lambda fit: (fit.rmse, len(fit.columns), fit.alpha, fit.boundaries))


def _w0(train: Data) -> _F64:
    """W0の順序を保ったまま、学習集合のみで石差尺度へ換算する。"""
    coefficients = np.asarray((*manual_evaluation._MIDDLE, 0, 0, 0, 0), dtype=np.float64)
    scores = train.x @ coefficients
    gain = max(0.0, float((scores @ train.y) / (scores @ scores)))
    return np.tile(coefficients * gain, (65, 1))


def _subset(data: Data, fraction: float) -> Data:
    """学習曲線用に対局を分断せず先頭の一定割合を採る。"""
    unique = tuple(dict.fromkeys(data.games))
    games = set(unique[: max(1, round(len(unique) * fraction))])
    mask = np.array([game in games for game in data.games])
    return Data(
        data.x[mask], data.stones[mask], data.y[mask], [g for g in data.games if g in games]
    )


def _rank(values: _F64) -> _F64:
    """同値に平均順位を付ける。"""
    _, inverse, counts = np.unique(values, return_inverse=True, return_counts=True)
    return np.asarray((np.cumsum(counts) - (counts + 1) / 2)[inverse], dtype=np.float64)


def _report_metrics(y: _F64, predicted: _F64, stones: _I64) -> dict[str, object]:
    """Phase 11の尺度を使い、今回の局面段階と順位相関に合わせる。"""
    report = _metrics(y / 64, predicted / 64, stones)
    report.pop('groups')
    truth_rank, pred_rank = _rank(y), _rank(predicted)
    report['spearman'] = (
        float(np.corrcoef(truth_rank, pred_rank)[0, 1])
        if np.std(truth_rank) and np.std(pred_rank)
        else None
    )
    return report


def main() -> None:
    """全候補と学習曲線を評価し、モデル係数と実測を新規ファイルへ出力する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path)
    parser.add_argument('out', type=Path)
    parser.add_argument('--level', type=int, default=5)
    args = parser.parse_args()
    if args.out.exists():
        raise FileExistsError(args.out)
    start = perf_counter_ns()
    with sqlite3.connect(f'{args.database.resolve().as_uri()}?mode=ro', uri=True) as db:
        train, val, test = (
            _load(db, split, args.level) for split in ('train', 'validation', 'test')
        )
    if (set(train.games) & set(val.games)) or (
        set(test.games) & (set(train.games) | set(val.games))
    ):
        raise ValueError('game crosses splits')
    feature_ns = perf_counter_ns() - start
    configs = (
        ('eval1-l1', 'global', (_CORE,), ((),)),
        ('eval1-l2', 'global', (_FULL,), ((),)),
        ('eval1-l3', 'step', (_FULL,), _CUTS),
        ('eval1-l4', 'linear', (_FULL,), _ANCHORS),
        ('eval1-l5', 'linear', _SMALL, _ANCHORS),
    )
    fits = {
        name: _select(train, val, mode, schemas, bounds) for name, mode, schemas, bounds in configs
    }
    winner = min(fits, key=lambda name: fits[name].rmse)
    cohorts = {'validation': val, 'test': test}
    weights = {'w0': _w0(train), **{name: fit.weights for name, fit in fits.items()}}
    curve = []
    for fraction in (0.25, 0.5, 1.0):
        subset = _subset(train, fraction)
        fit = _select(subset, val, 'linear', (_FULL,), _ANCHORS)
        curve.append({'samples': len(subset.y), 'validation_rmse': fit.rmse})
    results = {
        'level': args.level,
        'database_sha256': hashlib.sha256(args.database.read_bytes()).hexdigest(),
        'feature_ns': feature_ns,
        'elapsed_ns': perf_counter_ns() - start,
        'winner_by_validation_rmse': winner,
        'counts': {name: len(data.y) for name, data in {'train': train, **cohorts}.items()},
        'learning_curve_eval1_l4': curve,
        'fits': {
            name: {
                'validation_rmse': fit.rmse,
                'alpha': fit.alpha,
                'columns': fit.columns,
                'boundaries': fit.boundaries,
            }
            for name, fit in fits.items()
        },
        'metrics': {
            name: {
                split: _report_metrics(data.y, _predict(data, table), data.stones)
                for split, data in cohorts.items()
            }
            for name, table in weights.items()
        },
        'models': {
            name: np.rint(fit.weights * _SCALE).astype(np.int64).tolist()
            for name, fit in fits.items()
        },
    }
    with args.out.open('x', encoding='utf-8') as stream:
        json.dump(results, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write('\n')


if __name__ == '__main__':
    main()
