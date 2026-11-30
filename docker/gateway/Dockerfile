# syntax=docker/dockerfile:1
# 서명 검증한 LiteLLM 1.109.1 비특권 이미지에 개별 env 설정 조합 도구만 추가한다.
FROM ghcr.io/berriai/litellm-non_root@sha256:e9e15fe17b66fc8cda6ff7e18914e1d452785ca404fa20336ec447152f86daba
COPY start.py provision.py /opt/folqena-gateway/
ENTRYPOINT ["python", "/opt/folqena-gateway/start.py"]
CMD ["serve"]
