# syntax=docker/dockerfile:1
# OpenSearch 3.9.0에 한국어 Nori 플러그인을 설치한 이미지를 만든다.
FROM opensearchproject/opensearch:3.9.0
RUN /usr/share/opensearch/bin/opensearch-plugin install --batch analysis-nori
# ML Commons 모델 캐시. libtorch를 하위 경로(ml_cache/pytorch)에 읽기 전용으로 붙이면 Docker가 없는 상위
# 폴더를 root 소유로 만들어 모델 배포가 실패한다. 새 data 볼륨은 이 폴더의 소유권을 이미지에서 받는다.
RUN mkdir -p /usr/share/opensearch/data/ml_cache/pytorch
