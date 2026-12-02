"""Phase 11の教師ありNN・Ridgeを学習し、再開用状態と推論用係数を保存する。"""

from __future__ import annotations

import argparse
from hashlib import file_digest, sha256
from importlib import import_module
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
from tempfile import NamedTemporaryFile
from time import perf_counter, process_time
from types import ModuleType
from typing import BinaryIO, Callable, Iterator, Protocol, Sequence, TypedDict, cast

import numpy as np
from numpy.typing import NDArray

from reversi_player import bitboard, manual_evaluation, nn_evaluation
from tools.phase11_data import symmetries, RECORD
from tools.phase11_bench import _peak

_F32 = NDArray[np.float32]
_F64 = NDArray[np.float64]
_Integer = NDArray[np.int64]
_Records = NDArray[np.void]
_Numeric = _F32 | _F64


class _Split(TypedDict):
    """固定レコードを特定するmanifestの要素。"""

    file: str
    records: int
    stone_counts: dict[str, int]
    sha256: str


class _Settings(TypedDict):
    """NN-Aで固定した学習条件。"""

    seed: int
    epochs: int
    patience: int
    batch_size: int
    adam_lr: float
    adam_betas: list[float]
    adam_eps: float
    ridge_alphas: list[float]
    cpu_threads_allowed: list[int]


class _Tensor(Protocol):
    """隔離したPyTorchから読み出すテンソルの入出力。"""

    @property
    def grad(self) -> object: ...
    def detach(self) -> _Tensor: ...
    def clone(self) -> _Tensor: ...
    def flatten(self) -> _Tensor: ...
    def numpy(self) -> _F32: ...
    def tolist(self) -> list[float]: ...
    def __sub__(self, other: object) -> _Tensor: ...
    def __pow__(self, exponent: int) -> _Tensor: ...


class _Net(Protocol):
    """学習と再開に必要なPyTorchのモデル操作。"""

    def __call__(self, inputs: object) -> _Tensor: ...
    def __iter__(self) -> Iterator[object]: ...
    def train(self) -> object: ...
    def eval(self) -> object: ...
    def parameters(self) -> Iterator[_Tensor]: ...
    def state_dict(self) -> dict[str, _Tensor]: ...
    def load_state_dict(self, state: dict[str, _Tensor], *, strict: bool) -> object: ...


class _Optimizer(Protocol):
    """Adamの更新と状態復元。"""

    def zero_grad(self, *, set_to_none: bool) -> None: ...
    def step(self) -> object: ...
    def state_dict(self) -> object: ...
    def load_state_dict(self, state: object) -> None: ...


def _digest(path: Path) -> str:
    """内容のSHA-256を返す。"""
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def _new_json(path: Path, value: object) -> None:
    """実験原本のファイルを重複なく保存する。"""
    with path.open('x', encoding='utf-8') as handle:
        json.dump(value, handle, allow_nan=False, indent=2, ensure_ascii=False)
        handle.write('\n')


def _atomic(path: Path, serialize: Callable[[BinaryIO], object]) -> None:
    """同期済みの同一ディレクトリの一時ファイルを原子的に置き換える。"""
    with NamedTemporaryFile(dir=path.parent, prefix=path.name + '.', delete=False) as out:
        temporary = Path(out.name)
        try:
            serialize(cast(BinaryIO, out.file))
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            out.close()
            temporary.unlink()
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _copy_previous(state: Path, previous: Path) -> None:
    """最新世代を失う前に直前の正常世代を保護する。"""
    if state.is_file():

        def copy(handle: BinaryIO) -> None:
            """コピーを原子的書込みへ渡す。"""
            with state.open('rb') as source:
                shutil.copyfileobj(source, handle)

        _atomic(previous, copy)


def _source() -> dict[str, object]:
    """実バイトを記録し、HEADからの差を実行コードの識別子に含める。"""
    root = Path(__file__).resolve().parents[1]
    files = [
        'tools/phase11_train.py',
        'tools/phase11_data.py',
        'tools/phase11_bench.py',
        'reversi_player/nn_evaluation.py',
        'reversi_player/bitboard.py',
        'reversi_player/manual_evaluation.py',
    ]
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
    hashes = {name: _digest(root / name) for name in files}
    matched = all(
        hashlib_bytes(
            subprocess.check_output(
                ['git', 'show', f'{head}:{name}'], cwd=root, stderr=subprocess.DEVNULL
            )
        )
        == digest
        for name, digest in hashes.items()
        if subprocess.run(
            ['git', 'cat-file', '-e', f'{head}:{name}'], cwd=root, stderr=subprocess.DEVNULL
        ).returncode
        == 0
    ) and all(
        subprocess.run(
            ['git', 'cat-file', '-e', f'{head}:{name}'], cwd=root, stderr=subprocess.DEVNULL
        ).returncode
        == 0
        for name in files
    )
    return {'git_base': head, 'head_bytes_match': matched, 'source_sha256': hashes}


def hashlib_bytes(value: bytes) -> str:
    """バイト列のSHA-256を返す。"""
    return sha256(value).hexdigest()


def _records(directory: Path, split: _Split) -> _Records:
    """manifestに固定されたtrainまたはvalidationだけを読込む。"""
    if set(split) != {'file', 'sha256', 'records', 'stone_counts'} or split['file'] not in (
        'train.bin',
        'validation.bin',
    ):
        raise ValueError('invalid_training_split')
    path = directory / split['file']
    if _digest(path) != split['sha256'] or path.stat().st_size != split['records'] * RECORD.size:
        raise ValueError('data_manifest_mismatch')
    dtype = [('player', '<u8'), ('opponent', '<u8'), ('score', '<f4')]
    data = np.fromfile(path, dtype=dtype)
    if not bool(np.isfinite(data['score']).all()):
        raise ValueError('nonfinite_training_teacher')
    return cast(_Records, data)


def _input_planes(records: _Records) -> tuple[_F32, _Integer]:
    """Bitboardから手番相対の0/1入力と石数を取り出す。"""
    bits = np.stack((records['player'], records['opponent']), axis=1)
    shifts = np.arange(64, dtype=np.uint64)
    x = ((bits[:, :, None] >> shifts) & 1).reshape(-1, 128).astype(np.float32)
    return x, x.sum(axis=1).astype(np.int64)


def _inverse_d4() -> _Integer:
    """既存D4変換と同じ入力並びを取り出す添字を返す。"""
    forward = np.array(
        [[symmetries(1 << square)[k].bit_length() - 1 for square in range(64)] for k in range(8)]
    )
    reverse = np.argsort(forward, axis=1)
    return np.concatenate((reverse, reverse + 64), axis=1)


def _metrics(y: _Numeric, predicted: _Numeric, stones: _Integer) -> dict[str, object]:
    """共通validationで回帰・勝敗方向・石数・教師別の指標を返す。"""

    def group(truth: _Numeric, values: _Numeric) -> dict[str, object]:
        """同じ尺度の教師と予測を比較する。"""
        diff = truth.astype(np.float64) - values.astype(np.float64)
        mse = float(np.mean(diff**2))
        mae = float(np.mean(np.abs(diff)))
        labels = np.sign(np.rint(truth * 64))
        decisions = np.sign(np.rint(values * 64))
        draws = labels == 0
        corr = float(np.corrcoef(truth, values)[0, 1]) if np.std(truth) and np.std(values) else None
        return {
            'records': len(truth),
            'mse': mse,
            'rmse': mse**0.5,
            'mae': mae,
            'rmse_stones': mse**0.5 * 64,
            'mae_stones': mae * 64,
            'pearson': corr,
            'direction_accuracy': float(np.mean(labels == decisions)),
            'draws': int(draws.sum()),
            'predicted_draws': int((decisions == 0).sum()),
            'draw_recall': float(np.mean(decisions[draws] == 0)) if draws.any() else None,
            'out_of_range': float(np.mean(np.abs(values) > 1)),
            'min': float(values.min()),
            'max': float(values.max()),
        }

    masks = {
        'search': stones <= 15,
        'observed_self_play': stones > 15,
        'opening': stones <= 23,
        'middle': (stones >= 24) & (stones <= 48),
        'ending': stones >= 49,
    }
    metrics = group(y, predicted)
    metrics['groups'] = {
        key: group(y[mask], predicted[mask]) for key, mask in masks.items() if mask.any()
    }
    metrics['by_stones'] = {
        str(k): group(y[stones == k], predicted[stones == k]) for k in np.unique(stones)
    }
    return metrics


def _features(records: _Records) -> _F64:
    """手番側を黒に仮置きし、手作業評価と共有する8特徴を抽出する。"""
    return np.asarray(
        [
            manual_evaluation.mobility_features(bitboard.BitPosition(int(a), int(b)))
            for a, b, _ in records
        ],
        dtype=np.float64,
    )


def _ridge(
    train: _Records,
    valid: _Records,
    settings: _Settings,
    out: Path,
    stones: _Integer,
    provenance: dict[str, object],
) -> None:
    """教師の標準化をtrainに限定したRidgeを学習する。"""
    start = perf_counter()
    x = _features(train)
    v = _features(valid)
    feat_s = perf_counter() - start
    y, target = train['score'].astype(np.float64), valid['score'].astype(np.float64)
    mean, scale = x.mean(axis=0), x.std(axis=0)
    constant = scale == 0
    scale[constant] = 1
    z = (x - mean) / scale
    r = float(y.mean())
    gram = z.T @ z
    rhs = z.T @ (y - r)
    fit_start = perf_counter()
    options = []
    for alpha in settings['ridge_alphas']:
        standardized = np.linalg.solve(gram + alpha * np.eye(z.shape[1]), rhs)
        standardized[constant] = 0
        slope = standardized / scale
        intercept = r - float(mean @ slope)
        pred = v @ slope + intercept
        mse = float(np.mean((pred - target) ** 2))
        options.append((mse, alpha, slope, intercept, standardized))
    _, alpha, slope, intercept, standardized = min(options, key=lambda row: row[:2])
    values = [float(value) for value in slope] + [intercept]
    fit_s = perf_counter() - fit_start
    raw = _export(
        out / 'ridge.r11',
        nn_evaluation.RIDGE,
        values,
        {
            **provenance,
            'alpha': alpha,
            'best_epoch': None,
            'feature_order': [
                'corner',
                'mobility',
                'potential_mobility',
                'frontier',
                'stable_edge',
                'empty_corner_x',
                'empty_corner_c',
                'discs',
            ],
        },
    )
    predictions = v @ slope + intercept
    _, exported = nn_evaluation.load_parameters(out / 'ridge.r11')
    deployed = v @ exported[:-1] + exported[-1]
    if not np.allclose(predictions, deployed, atol=1e-5, rtol=1e-5):
        raise ValueError('ridge_export_prediction_mismatch')
    _new_json(
        out / 'ridge.json',
        {
            'alpha': alpha,
            'coefficients': values,
            'standardized_coefficients': standardized.tolist(),
            'features_s': feat_s,
            'fit_s': fit_s,
            'rss_bytes': _peak(),
            'fit_grid': [
                {
                    'alpha': row[1],
                    'mse': row[0],
                    'coefficients': row[2].tolist(),
                    'intercept': row[3],
                }
                for row in options
            ],
            'scale': scale.tolist(),
            'mean': mean.tolist(),
            'teacher_mean': r,
            'objective': 'sum(square(y-error)) + alpha * sum(square(coef))',
            'model': raw,
            'metrics': _metrics(target, predictions, stones),
            'constant_zero': _metrics(target, np.zeros_like(target), stones),
            'constant_mean': _metrics(target, np.full_like(target, r), stones),
            'export_max_abs_error': float(np.max(np.abs(predictions - deployed))),
        },
    )


def _export(
    path: Path, kind: int, values: Sequence[float], provenance: dict[str, object]
) -> dict[str, object]:
    """推論版を凍結し、由来と実バイトの識別子を保管する。"""
    raw = nn_evaluation.encode_parameters(kind, values)
    with path.open('xb') as stream:
        stream.write(raw)
    digest = hashlib_bytes(raw)
    info = {
        **provenance,
        'format_version': 1,
        'sha256': digest,
        'model_id': 'sha256:' + digest,
        'path': path.name,
        'dtype': '<f4',
        'view': 'side_to_move',
        'normalization': 'divide_score_by_64',
        'coords': 'a1-first, 8*y+x',
        'input_order': 'mover64, opponent64'
        if kind == nn_evaluation.NN
        else 'eight mover-relative features',
        'layers': list(nn_evaluation.LAYERS) if kind == nn_evaluation.NN else None,
        'activation': 'ReLU; linear output' if kind == nn_evaluation.NN else 'linear',
        'weights': 'row-major outputs; biases after each layer'
        if kind == nn_evaluation.NN
        else 'coefficients; intercept last',
    }
    _new_json(path.with_suffix('.manifest.json'), info)
    return info


def _new_nn(torch: ModuleType, seed: int, settings: _Settings) -> tuple[_Net, _Optimizer]:
    """固定seedで全結合モデルと事前登録したAdamを初期化する。"""
    random.seed(seed)
    torch.manual_seed(seed)
    torch.use_deterministic_algorithms(True)
    layers = []
    for i, (n, m) in enumerate(zip(nn_evaluation.LAYERS, nn_evaluation.LAYERS[1:])):
        layers.append(torch.nn.Linear(n, m))
        if i < len(nn_evaluation.LAYERS) - 2:
            layers.append(torch.nn.ReLU())
    net = torch.nn.Sequential(*layers)
    opt = torch.optim.Adam(
        net.parameters(),
        lr=settings['adam_lr'],
        betas=tuple(settings['adam_betas']),
        eps=settings['adam_eps'],
    )
    return cast(_Net, net), cast(_Optimizer, opt)


def _epoch(
    torch: ModuleType,
    data: tuple[_F32, _F32],
    net: _Net,
    opt: _Optimizer,
    rng: np.random.Generator,
    inverse: _Integer,
    batch: int,
) -> float:
    """固定乱数でD4と並び順を決め、有限な勾配で1 epochを学習する。"""
    x, y = data
    net.train()
    order = torch.randperm(len(y)).numpy()
    transforms = rng.integers(0, 8, size=len(y))
    total = 0.0
    for start in range(0, len(y), batch):
        index = order[start : start + batch]
        augmented = x[index[:, None], inverse[transforms[index]]]
        target = torch.from_numpy(y[index])
        opt.zero_grad(set_to_none=True)
        output = net(torch.from_numpy(augmented)).flatten()
        loss = torch.mean((output - target) ** 2)
        if not bool(torch.isfinite(loss).item()):
            raise ValueError('nonfinite_training_loss')
        loss.backward()
        if not all(bool(torch.isfinite(p.grad).all().item()) for p in net.parameters()):
            raise ValueError('nonfinite_training_gradient')
        opt.step()
        total += float(loss.item()) * len(index)
    if not all(bool(torch.isfinite(p).all().item()) for p in net.parameters()):
        raise ValueError('nonfinite_training_parameter')
    return total / len(y)


def _predict(torch: ModuleType, net: _Net, x: _F32) -> _F32:
    """評価モードでCPU推論して同じ順序の予測を返す。"""
    net.eval()
    with torch.inference_mode():
        return net(torch.from_numpy(x)).flatten().numpy().copy()


def _fit_nn(
    torch: ModuleType,
    train: _Records,
    valid: _Records,
    settings: _Settings,
    args: argparse.Namespace,
    provenance: dict[str, object],
    keys: dict[str, object],
) -> None:
    """epoch境界の検証済みcheckpointからNNの学習を再開できるようにする。"""
    x, _ = _input_planes(train)
    v, stones = _input_planes(valid)
    y, target = train['score'].copy(), valid['score'].copy()
    inverse = _inverse_d4()
    rng = np.random.default_rng(settings['seed'])
    torch.set_num_threads(args.threads)
    net, opt = _new_nn(torch, settings['seed'], settings)
    latest = args.out / 'latest.pt'
    bestfile = args.out / 'best.pt'
    expected = {
        **keys,
        'threads': args.threads,
        'torch': torch.__version__,
        'numpy': np.__version__,
    }
    history, best_loss, best_epoch, no_improvement = [], float('inf'), 0, 0
    best_state = None
    if args.resume:
        state = torch.load(args.resume, map_location='cpu', weights_only=False)
        if state['key'] != expected:
            raise ValueError('checkpoint_fingerprint_mismatch')
        history = state['history']
        if state['epoch'] != len(history) or state['epoch'] < state['best_epoch']:
            raise ValueError('invalid_checkpoint_epoch')
        net.load_state_dict(state['model'], strict=True)
        opt.load_state_dict(state['optimizer'])
        best_state, best_epoch, best_loss = state['best'], state['best_epoch'], state['best_loss']
        no_improvement = state['no_improvement']
        rng.bit_generator.state = state['d4_rng']
        random.setstate(state['python_rng'])
        torch.set_rng_state(state['torch_rng'])
    ceiling = min(settings['epochs'], args.stop_after or settings['epochs'])
    fit_started = perf_counter()
    cpu_started = process_time()
    for epoch in range(len(history) + 1, ceiling + 1):
        if no_improvement >= settings['patience']:
            break
        start = perf_counter()
        loss = _epoch(torch, (x, y), net, opt, rng, inverse, settings['batch_size'])
        after_train = perf_counter()
        pred = _predict(torch, net, v)
        score = float(np.mean((target.astype(np.float64) - pred) ** 2))
        if not np.isfinite(score):
            raise ValueError('nonfinite_validation_loss')
        validation_s = perf_counter() - after_train
        improve = score < best_loss
        if improve:
            best_epoch, best_loss = epoch, score
            best_state = {name: param.detach().clone() for name, param in net.state_dict().items()}
            no_improvement = 0
        else:
            no_improvement += 1
        history.append(
            {
                'epoch': epoch,
                'train_mse': loss,
                'validation_mse': score,
                'train_s': after_train - start,
                'validation_s': validation_s,
            }
        )
        state = {
            'key': expected,
            'epoch': epoch,
            'model': net.state_dict(),
            'optimizer': opt.state_dict(),
            'best': best_state,
            'best_epoch': best_epoch,
            'best_loss': best_loss,
            'history': history,
            'no_improvement': no_improvement,
            'd4_rng': rng.bit_generator.state,
            'python_rng': random.getstate(),
            'torch_rng': torch.get_rng_state(),
        }
        save_start = perf_counter()
        _copy_previous(latest, args.out / 'previous.pt')
        _atomic(latest, lambda f: torch.save(state, f))
        if improve:
            _atomic(bestfile, lambda f: torch.save(state, f))
        history[-1]['checkpoint_s'] = perf_counter() - save_start
        print(json.dumps(history[-1]), flush=True)
    if args.stop_after is not None and ceiling < settings['epochs']:
        return
    if best_state is None:
        raise ValueError('training_produced_no_checkpoint')
    net.load_state_dict(best_state, strict=True)
    # 再開直後に学習が終了する場合も、選ばれた状態を別名で保持する。
    if not bestfile.exists():
        _atomic(
            bestfile,
            lambda f: torch.save({'key': expected, 'model': best_state, 'epoch': best_epoch}, f),
        )
    pred = _predict(torch, net, v)
    views = np.stack([_predict(torch, net, v[:, indices].copy()) for indices in inverse])
    spread = views.max(axis=0) - views.min(axis=0)
    parameters = [
        float(value)
        for layer in net
        if isinstance(layer, torch.nn.Linear)
        for part in (layer.weight, layer.bias)
        for value in part.detach().flatten().tolist()
    ]
    model = _export(
        args.out / 'nn.r11',
        nn_evaluation.NN,
        parameters,
        {
            **provenance,
            'best_epoch': best_epoch,
            'threads': args.threads,
            'parameter_count': len(parameters),
        },
    )
    _new_json(
        args.out / 'nn.json',
        {
            'model': model,
            'best_epoch': best_epoch,
            'validation_mse': best_loss,
            'epochs': len(history),
            'early_stopped': no_improvement >= settings['patience'],
            'history': history,
            'metrics': _metrics(target, pred, stones),
            'd4': {
                'mean_range': float(spread.mean()),
                'p95_range': float(np.quantile(spread, 0.95)),
                'max_range': float(spread.max()),
            },
            'wall_s': perf_counter() - fit_started,
            'cpu_s': process_time() - cpu_started,
            'rss_bytes': _peak(),
            'latest_sha256': _digest(latest),
            'best_sha256': _digest(bestfile),
        },
    )


def _probe(torch: ModuleType, train: _Records, settings: _Settings, out: Path) -> None:
    """過学習とCPUスレッドの試走を、本学習から独立した状態で確認する。"""
    x, _ = _input_planes(train[:8192])
    y = train['score'][: len(x)].copy()
    torch.set_num_threads(1)
    net, opt = _new_nn(torch, settings['seed'], settings)
    inputs, target = torch.from_numpy(x[:16]), torch.from_numpy(y[:16])
    losses = []
    for _ in range(300):
        opt.zero_grad(set_to_none=True)
        loss = torch.mean((net(inputs).flatten() - target) ** 2)
        loss.backward()
        if not all(bool(torch.isfinite(p.grad).all().item()) for p in net.parameters()):
            raise ValueError('nonfinite_probe_gradient')
        opt.step()
        losses.append(float(loss.item()))
    if not losses[-1] < losses[0] * 0.05:
        raise ValueError('failed_small_overfit_probe')
    durations = {}
    inverse = _inverse_d4()
    for threads in settings['cpu_threads_allowed']:
        torch.set_num_threads(threads)
        net, opt = _new_nn(torch, settings['seed'], settings)
        rng = np.random.default_rng(settings['seed'])
        _epoch(torch, (x, y), net, opt, rng, inverse, settings['batch_size'])
        start = perf_counter()
        _epoch(torch, (x, y), net, opt, rng, inverse, settings['batch_size'])
        durations[str(threads)] = perf_counter() - start
    _new_json(
        out / 'probe.json',
        {
            'overfit_first_mse': losses[0],
            'overfit_last_mse': losses[-1],
            'overfit_curve': losses,
            'threads_seconds': durations,
            'threads_selected': int(min(durations, key=lambda k: durations[k])),
            'records': len(y),
            'peak_rss': _peak(),
        },
    )


def main() -> None:
    """監査manifestに従い、指定された学習工程だけを行う。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('probe', 'ridge', 'nn'))
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--threads', type=int, default=1)
    parser.add_argument('--stop-after', type=int)
    parser.add_argument('--resume', type=Path)
    args = parser.parse_args()
    if args.resume is None:
        args.out.mkdir(parents=True)
    elif not args.out.is_dir():
        parser.error('resume requires an owned output directory')
    torch = import_module('torch') if args.mode != 'ridge' else None
    config = json.loads(args.config.read_bytes())
    settings = cast(_Settings, config['training'])
    manifest_path = args.data / 'manifest.json'
    manifest = json.loads(manifest_path.read_bytes())
    if manifest['config_sha256'] != _digest(args.config):
        raise ValueError('dataset_config_mismatch')
    start = perf_counter()
    train, valid = (
        _records(args.data, manifest['files'][name]) for name in ('train', 'validation')
    )
    data_load = perf_counter() - start
    source = _source()
    keys = {
        'config_sha256': manifest['config_sha256'],
        'dataset_sha256': _digest(manifest_path),
        'sources': source['source_sha256'],
    }
    provenance = {
        **keys,
        **source,
        'seed': settings['seed'],
        'argv': sys_argv(),
        'read_s': data_load,
    }
    if torch is None:
        _, stones = _input_planes(valid)
        _ridge(train, valid, settings, args.out, stones, provenance)
    elif args.mode == 'probe':
        _probe(torch, train, settings, args.out)
    else:
        _fit_nn(torch, train, valid, settings, args, provenance, keys)


def sys_argv() -> list[str]:
    """入力された実コマンドをそのまま記録する。"""
    import sys

    return sys.orig_argv


if __name__ == '__main__':
    main()
