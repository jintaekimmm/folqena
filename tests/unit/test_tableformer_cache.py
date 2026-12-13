"""
TableFormer projection 캐시가 원래 torch 계산과 같은 값을 돌려주는지 검사한다.

torch가 있는 구조 분석 이미지(docker/test-structure)에서만 실행하고, 없으면 건너뛴다.
"""

import pytest

pytest.importorskip("torch")

import torch  # noqa: E402
import torch.nn.functional as functional  # noqa: E402

from worker import tableformer_cache  # noqa: E402
from worker.tableformer_cache import ProjectionCache, install_projection_cache  # noqa: E402

EMBEDDING = 64


def projection_weights() -> tuple[torch.Tensor, torch.Tensor]:
    """
    query·key·value를 묶은 고정 난수 projection 가중치와 bias를 만든다.

    :return: (3 × EMBEDDING, EMBEDDING) 가중치와 (3 × EMBEDDING) bias.
    """

    generator = torch.Generator().manual_seed(7)
    weight = torch.randn(3 * EMBEDDING, EMBEDDING, generator=generator)
    bias = torch.randn(3 * EMBEDDING, generator=generator)
    return weight, bias


def assert_same(left: tuple[torch.Tensor, ...], right: tuple[torch.Tensor, ...]) -> None:
    """
    두 projection 결과가 모양·값 모두 정확히 같은지 확인한다.

    :param left: 기대 결과.
    :param right: 비교할 결과.
    :return: 없음.
    """

    assert len(left) == len(right)
    for expected, actual in zip(left, right, strict=True):
        assert expected.shape == actual.shape
        assert torch.equal(expected, actual)


def test_reused_memory_projection_matches_original() -> None:
    """
    같은 memory 텐서로 여러 번 부르면 두 번째부터 재사용하고, 값은 원래 함수와 같다.

    :return: 없음.
    """

    weight, bias = projection_weights()
    cache = ProjectionCache()
    memory = torch.randn(30, 1, EMBEDDING)

    with torch.no_grad():
        for _ in range(3):
            query = torch.randn(1, 1, EMBEDDING)
            expected = cache.original(query, memory, memory, weight, bias)
            assert_same(expected, cache.project(query, memory, memory, weight, bias))

    assert cache.computed == 1
    assert cache.reused == 2


def test_growing_self_attention_key_is_recomputed() -> None:
    """
    태그 행이 늘어난 key는 새 객체이므로 재사용하거나 이어 붙이지 않고 원래 함수로 다시 계산한다.

    행을 나눠 계산하면 amd64에서 비트 단위로 달라지므로 늘어난 key는 항상 전체를 계산해야 한다.

    :return: 없음.
    """

    weight, bias = projection_weights()
    cache = ProjectionCache()
    rows = torch.randn(12, 1, EMBEDDING)

    with torch.no_grad():
        for length in range(1, 13):
            key = rows[:length].clone()
            query = key[-1:]
            expected = cache.original(query, key, key, weight, bias)
            assert_same(expected, cache.project(query, key, key, weight, bias))

    assert cache.computed == 12
    assert cache.reused == 0


def test_gradient_and_self_projection_use_original() -> None:
    """
    gradient 계산 중이거나 query와 key가 같은 호출은 캐시를 거치지 않는다.

    :return: 없음.
    """

    weight, bias = projection_weights()
    cache = ProjectionCache()
    tokens = torch.randn(3, 1, EMBEDDING)

    with torch.enable_grad():
        cache.project(tokens[-1:], tokens, tokens, weight, bias)

    with torch.no_grad():
        cache.project(tokens, tokens, tokens, weight, bias)

    assert cache.entries == {}


def test_install_skips_unverified_torch(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    검증하지 않은 torch 버전에서는 함수를 바꾸지 않는다.

    :param monkeypatch: VERIFIED_TORCH_VERSION을 바꾸는 pytest 도구.
    :return: 없음.
    """

    original = functional._in_projection_packed
    monkeypatch.setattr(tableformer_cache, "VERIFIED_TORCH_VERSION", "0.0.0")

    assert install_projection_cache() is None
    assert functional._in_projection_packed is original


def test_install_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    두 번 설치해도 캐시를 겹쳐 감싸지 않고, 검사 뒤 원래 함수로 되돌린다.

    :param monkeypatch: torch 함수를 검사 뒤 되돌리는 pytest 도구.
    :return: 없음.
    """

    monkeypatch.setattr(functional, "_in_projection_packed", functional._in_projection_packed)
    monkeypatch.setattr(
        tableformer_cache, "VERIFIED_TORCH_VERSION", torch.__version__.split("+")[0]
    )

    first = install_projection_cache()
    second = install_projection_cache()

    assert first is not None
    assert second is first
