"""
TableFormer 디코더의 cross-attention 입력 projection을 재사용해 표 단계 시간을 줄인다.

TableFormer(docling-ibm-models)는 표 태그를 하나 만들 때마다 디코더 전체를 다시 실행한다.
cross-attention은 매번 같은 이미지 특징(memory) 텐서 전체의 K/V projection을 다시 계산한다.
이 모듈은 torch.nn.functional._in_projection_packed를 감싸, 같은 key 객체로 다시 부르면
직전 K/V 결과를 돌려주고 query projection만 원래 함수와 같은 연산으로 계산한다.
같은 입력에 같은 연산을 다시 하지 않을 뿐이라 값이 비트 단위로 같다.

self-attention의 늘어나는 태그 행만 따로 계산하는 방식은 쓰지 않는다. 행렬 곱 크기가 달라져
amd64(AVX2)에서 결과가 비트 단위로 달라졌다.
torch 비공개 함수에 기대므로 VERIFIED_TORCH_VERSION과 같은 torch에서만 켠다.
다르면 바꾸지 않고 원래 계산을 쓴다. 파서 자식 프로세스(문서 하나) 안에서만 켠다.
"""

from dataclasses import dataclass

import torch
import torch.nn.functional as functional

# 이 캐시의 결과 동일성을 확인한 torch 버전(로컬 버전 표기 +cpu 등은 뺀다).
VERIFIED_TORCH_VERSION = "2.14.1"


@dataclass
class CachedProjection:
    """
    가중치 하나에 대해 마지막으로 계산한 key 텐서와 그 K/V projection.

    key 텐서를 붙잡아 두어 같은 객체인지(is) 비교한다.
    해제된 텐서의 id가 재사용되어 잘못 맞추는 일을 막는다.
    """

    key: torch.Tensor
    key_version: int
    key_projection: torch.Tensor
    value_projection: torch.Tensor


class ProjectionCache:
    """
    _in_projection_packed 호출을 가로채 K/V projection을 재사용하고 사용 횟수를 센다.
    """

    def __init__(self) -> None:
        """
        원래 함수와 빈 캐시를 준비한다.

        :return: 없음.
        """

        self.original = functional._in_projection_packed
        self.entries: dict[int, CachedProjection] = {}
        self.reused = 0
        self.computed = 0

    def project(
        self,
        query: torch.Tensor,
        key: torch.Tensor,
        value: torch.Tensor,
        weight: torch.Tensor,
        bias: torch.Tensor | None = None,
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        """
        query·key·value의 입력 projection을 계산한다. 원래 함수와 같은 값을 돌려준다.

        query와 key가 다르고 key와 value가 같은 객체인 경우(TableFormer 디코더의
        attention)만 캐시를 쓴다. 직전과 같은 key 객체·버전이면 K/V를 재사용하고,
        아니면 원래 함수로 계산해 저장한다.
        학습(gradient 계산) 중이거나 다른 형태의 호출은 원래 함수를 그대로 부른다.

        :param query: query 텐서.
        :param key: key 텐서.
        :param value: value 텐서.
        :param weight: query·key·value를 묶은 projection 가중치.
        :param bias: 묶은 projection bias.
        :return: (query projection, key projection, value projection).
        """

        if query is key or key is not value or torch.is_grad_enabled():
            query_projection, key_projection, value_projection = self.original(
                query, key, value, weight, bias
            )
            return query_projection, key_projection, value_projection

        entry = self.entries.get(id(weight))

        if entry is not None and entry.key is key and entry.key_version == key._version:
            # 원래 함수와 같은 방식으로 가중치·bias를 나눠 query projection만 계산한다.
            embedding = query.size(-1)
            weight_query = weight.split([embedding, embedding * 2])[0]
            bias_query = None if bias is None else bias.split([embedding, embedding * 2])[0]
            self.reused += 1
            query_projection = functional.linear(query, weight_query, bias_query)
            return query_projection, entry.key_projection, entry.value_projection

        self.computed += 1
        query_projection, key_projection, value_projection = self.original(
            query, key, value, weight, bias
        )
        self.entries[id(weight)] = CachedProjection(
            key, key._version, key_projection, value_projection
        )
        return query_projection, key_projection, value_projection


def install_projection_cache() -> ProjectionCache | None:
    """
    검증한 torch 버전이면 이 프로세스의 _in_projection_packed를 캐시 버전으로 바꾼다.

    이미 설치했으면 새로 감싸지 않고 기존 캐시를 돌려준다.

    :return: 설치한 캐시(사용 횟수 확인용). torch 버전이 다르면 바꾸지 않고 None.
    """

    if torch.__version__.split("+")[0] != VERIFIED_TORCH_VERSION:
        return None

    current = getattr(functional._in_projection_packed, "__self__", None)
    if isinstance(current, ProjectionCache):
        return current

    cache = ProjectionCache()
    functional._in_projection_packed = cache.project
    return cache
