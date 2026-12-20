"""Candidate-D準備入口が研究済みのSpeed設定を渡すことを検証する。"""

from __future__ import annotations

from functools import partial

import pytest

from tools import candidate_d


def test_candidate_uses_s5_and_restores_search(monkeypatch: pytest.MonkeyPatch) -> None:
    """通常の通信入口にs5を適用し、終了時には元の探索関数を戻す。"""
    original = candidate_d.timed_search.search_iterative
    called = []

    def observe() -> None:
        """通信入口で有効な探索呼び出しを観測する。"""
        selected = candidate_d.timed_search.search_iterative
        assert isinstance(selected, partial)
        assert selected.func is original
        assert selected.keywords == {'speed_options': candidate_d.SPEED_OPTIONS}
        called.append(True)

    monkeypatch.setattr(candidate_d.reversi, 'main', observe)
    candidate_d.main()
    assert called == [True]
    assert candidate_d.timed_search.search_iterative is original
