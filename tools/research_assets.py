"""研究資産の配置を解決し、登録された実bytes hashと照合する。

外部の共通作業フォルダ、リポジトリ内の ``evaluation_results`` ミラー、
``REVERSI_RESEARCH_ASSETS`` で指定したルートの順に候補を探す。実体は存在するが
hashが登録値と異なる場合は、別の候補へ黙って切り替えず明示的に失敗する。
"""

from __future__ import annotations

from hashlib import file_digest
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EXTERNAL_ROOT = ROOT.parent.parent
MIRROR_ROOT = ROOT / 'evaluation_results'
ROOT_ENV = 'REVERSI_RESEARCH_ASSETS'

# Candidate-A/Bの登録・監査・実行に必要な資産。ASSETSルートを選ぶ前に、
# これらが同じルートに揃っていることを確認する。
CORE_MARKERS = (
    'submission-a/20261213-01/opening-audit.json',
    'submission-a/20261213-01/opening-population.json',
    'submission-a/20261213-01/opening-eligible-population.json',
    'submission-a/20261213-01/opening-pools.json',
    'submission-a/20261213-01/p/analysis.json',
    'submission-b/20261214-01/eligible-held-out-population.json',
    'submission-b/20261214-01/opening-audit.json',
    'sb/submissions/phase10b/ranger-phase10b-fixed-bb-d6-20261201-bf84ab2.zip',
    'depth/20261204-01/runtime/reversi_player/reversi.py',
    'manual-a/20261205-01/manual_pairs.py',
    'phase6-5-supervised-20261118/normalized.jsonl',
    'ag/evaluation_results/phase11/nn-a-20261202/teacher.zip',
)


class AssetResolutionError(ValueError):
    """研究資産の所在またはhashが登録条件と一致しない。"""


def roots() -> tuple[Path, ...]:
    """環境変数、外部共通フォルダ、リポジトリ内ミラーの優先順を返す。

    同じディレクトリが重複する場合は最初の1件だけを残す。
    """
    values: list[Path] = []
    override = os.environ.get(ROOT_ENV)
    if override:
        values.append(Path(override).expanduser().resolve())
    values.extend((EXTERNAL_ROOT.resolve(), MIRROR_ROOT.resolve()))
    return tuple(dict.fromkeys(values))


def sha256_file(path: Path) -> str:
    """実ファイルbytesのSHA-256を返す。"""
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def resolve_asset(relative: str | Path, *, expected_sha256: str | None = None) -> Path:
    """研究資産の実パスを返す。

    絶対パスはそのまま、相対パスは :func:`roots` の順に探索する。``expected_sha256``
    を指定した場合は実体のhashを照合し、不一致なら :class:`AssetResolutionError` を
    送出する。実体がどの候補にも無い場合も同じ例外を送出する。
    """
    path = Path(relative)
    candidates = (path,) if path.is_absolute() else tuple(root / path for root in roots())
    searched = ', '.join(str(candidate) for candidate in candidates)
    for candidate in candidates:
        if not candidate.is_file():
            continue
        if expected_sha256 is None:
            return candidate
        actual = sha256_file(candidate)
        if actual != expected_sha256:
            raise AssetResolutionError(
                f'asset_hash_mismatch: {candidate} expected={expected_sha256} actual={actual}'
            )
        return candidate
    raise AssetResolutionError(f'asset_not_found: {path}; searched: {searched}')


def asset_root(markers: tuple[str, ...] = CORE_MARKERS) -> Path:
    """必須markerが全て揃う研究資産ルートを返す。

    外部共通フォルダが無い、または必須資産が欠ける場合はリポジトリ内ミラーを選ぶ。
    どの候補にも全markerが揃わない場合は、候補ごとの不足一覧を含む例外を送出する。
    """
    attempts: list[str] = []
    for root in roots():
        missing = [marker for marker in markers if not (root / marker).is_file()]
        if not missing:
            return root
        attempts.append(f'{root} missing={missing}')
    raise AssetResolutionError('asset_root_not_found: ' + '; '.join(attempts))
