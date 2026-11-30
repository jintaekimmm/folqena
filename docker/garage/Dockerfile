# syntax=docker/dockerfile:1
# Garage 바이너리와 env 설정 생성·명시적 초기화 도구를 비특권 사용자로 실행한다.
FROM dxflrs/garage:v2.5.0 AS garage
FROM python:3.13.18-slim-bookworm
COPY --from=garage /garage /usr/local/bin/garage
# 실행 이미지는 표준 라이브러리만 쓴다. 기본 이미지의 pip(내장 msgpack·urllib3 등)는 쓰지 않으면서
# 스캔에서 취약점으로 잡히므로 지운다.
RUN python -m pip uninstall --yes pip
RUN groupadd --gid 10001 garage && useradd --uid 10001 --gid 10001 --no-create-home garage \
    && mkdir -p /var/lib/garage/meta /var/lib/garage/data \
    && chown -R 10001:10001 /var/lib/garage
COPY start.py provision.py /opt/garage/
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "/opt/garage/start.py"]
