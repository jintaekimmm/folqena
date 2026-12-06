# syntax=docker/dockerfile:1
# Debian bookworm(oldstable)의 보안 수정(oldstable-security)은 Python 기반 이미지가 Debian 정기 갱신으로 다시
# 빌드될 때까지 들어오지 않으므로, Python 기반 단계에서 빌드할 때 apt upgrade로 적용한다.
# 이 날짜를 바꾸면 해당 계층의 빌드 캐시가 무효화되어 그날 기준 보안 수정을 다시 받는다(월간 스캔 때 갱신).
ARG DEBIAN_SECURITY_UPDATES=2026-12-06
FROM ghcr.io/astral-sh/uv:0.7.12 AS uv
FROM python:3.13.18-slim-bookworm AS toolchain
ARG DEBIAN_SECURITY_UPDATES
RUN echo "Debian security updates as of ${DEBIAN_SECURITY_UPDATES}" \
    && apt-get update && apt-get -y upgrade && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app

FROM toolchain AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY licenses ./licenses
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM base AS checks
# 합성 한글 OCR fixture 생성용 공개 폰트. 제품 runtime에는 포함하지 않는다.
RUN apt-get update && apt-get install -y --no-install-recommends fonts-nanum=20200506-1 \
    && rm -rf /var/lib/apt/lists/*
COPY tests ./tests
COPY docker ./docker
# docker/create-env 단위 검사용 예시 env(비밀 값 없음). runtime 이미지에는 넣지 않는다.
COPY .env.example .env.local.example ./
RUN uv sync --locked
CMD ["/app/.venv/bin/pytest", "tests/unit"]

# 관리·채팅 화면(React SPA)은 Node로 빌드만 하고 결과 정적 파일만 runtime에 복사한다.
FROM node:22.23.5-bookworm-slim AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.13.18-slim-bookworm AS runtime
ARG DEBIAN_SECURITY_UPDATES
RUN echo "Debian security updates as of ${DEBIAN_SECURITY_UPDATES}" \
    && apt-get update && apt-get -y upgrade && rm -rf /var/lib/apt/lists/*
# 비포함 한글 폰트가 있는 PDF도 페이지 미리보기에서 렌더할 수 있도록 공개 폰트를 고정한다.
RUN apt-get update && apt-get install -y --no-install-recommends fonts-nanum=20200506-1 \
    && rm -rf /var/lib/apt/lists/*
# 실행 이미지는 uv로 만든 가상환경만 쓴다. 기본 이미지의 pip(내장 msgpack·urllib3 등)는 쓰지 않으면서
# 스캔에서 취약점으로 잡히므로 지운다.
RUN python -m pip uninstall --yes pip
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
RUN groupadd --gid 10001 folqena && useradd --uid 10001 --gid 10001 --no-create-home folqena
WORKDIR /app
COPY --from=base /app/.venv /app/.venv
COPY --from=frontend /frontend/dist /app/web
# 배포 이미지에 프로젝트 라이선스와 제3자 고지·폰트 라이선스 원문을 함께 둔다.
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY licenses ./licenses
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--timeout-graceful-shutdown", "25", "--no-access-log"]

# RapidOCR/ONNX Runtime wheel은 소스·문서 변경과 별도 계층에서 설치한다.
FROM toolchain AS ocr-dependencies
ARG OCR_EXTRA=ocr
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --extra "$OCR_EXTRA"
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libgl1 libglib2.0-0 fonts-nanum=20200506-1 \
    && rm -rf /var/lib/apt/lists/*
ENV HF_HUB_OFFLINE=1 \
    OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1

# OCR 검사는 호스트 아키텍처의 CPU에서 실행한다. Mac 호스트 OCR 서비스도 CPU만 사용한다.
FROM ocr-dependencies AS ocr-checks
ARG OCR_EXTRA=ocr
COPY README.md LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY licenses ./licenses
COPY src ./src
RUN uv sync --locked --no-dev --no-editable --extra "$OCR_EXTRA"
COPY tests ./tests
COPY docker ./docker
COPY .env.example .env.local.example ./
CMD ["/app/.venv/bin/python", "/app/docker/ocr-probe.py"]

# 독립 인식기의 공유 라이브러리를 모아 기본 OCR/Pillow의 라이브러리 검색과 분리한다.
FROM toolchain AS word-spacing-dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr=5.3.0-2 tesseract-ocr-kor=1:4.1.0-2 tesseract-ocr-eng=1:4.1.0-2 \
    && mkdir -p /opt/word-spacing/bin /opt/word-spacing/lib /opt/word-spacing/tessdata \
    && cp /usr/bin/tesseract /opt/word-spacing/bin/ \
    && ldd /usr/bin/tesseract | awk '/=> \// {print $3}' | xargs -r cp -L -t /opt/word-spacing/lib/ \
    && cp /usr/share/tesseract-ocr/5/tessdata/kor.traineddata /opt/word-spacing/tessdata/ \
    && cp /usr/share/tesseract-ocr/5/tessdata/eng.traineddata /opt/word-spacing/tessdata/ \
    && rm -rf /var/lib/apt/lists/*

# 레이아웃·표 구조 모델과 공백 보조 인식기는 API/기본 OCR 이미지와 분리한 구조 worker에만 설치한다.
FROM ocr-dependencies AS structure-runtime
# torch 등 큰 의존성은 소스와 분리한 계층에 먼저 설치한다. 소스만 바뀌면 이 계층(수 GB)을 다시 만들지 않는다.
RUN uv sync --locked --no-dev --no-install-project --extra ocr --extra structure
COPY --from=word-spacing-dependencies /opt/word-spacing /opt/word-spacing
COPY README.md LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY licenses ./licenses
COPY src ./src
RUN uv sync --locked --no-dev --no-editable --extra ocr --extra structure
ENV PATH="/app/.venv/bin:$PATH" XDG_CACHE_HOME=/tmp/cache
# 실행 이미지는 uv로 만든 가상환경만 쓴다. 기본 이미지의 pip(내장 msgpack·urllib3 등)는 쓰지 않으면서
# 스캔에서 취약점으로 잡히므로 지운다.
RUN /usr/local/bin/python -m pip uninstall --yes pip
RUN groupadd --gid 10001 folqena && useradd --uid 10001 --gid 10001 --no-create-home folqena
USER 10001:10001
CMD ["python", "-m", "worker.main"]

# 실제 모델 계약 검사의 pytest 의존성은 운영 worker 이미지와 분리한다.
FROM ocr-checks AS ocr-tests
ARG OCR_EXTRA=ocr
RUN uv sync --locked --extra "$OCR_EXTRA"

# OCR worker의 추론 wheel은 분리하고 API의 기본 이미지는 유지한다.
FROM ocr-checks AS ocr-runtime
ENV PATH="/app/.venv/bin:$PATH" XDG_CACHE_HOME=/tmp/cache
# 실행 이미지는 uv로 만든 가상환경만 쓴다. 기본 이미지의 pip(내장 msgpack·urllib3 등)는 쓰지 않으면서
# 스캔에서 취약점으로 잡히므로 지운다.
RUN /usr/local/bin/python -m pip uninstall --yes pip
RUN groupadd --gid 10001 folqena && useradd --uid 10001 --gid 10001 --no-create-home folqena
USER 10001:10001
CMD ["python", "-m", "worker.main"]

# 브라우저·OS 라이브러리는 소스/테스트 변경과 별도 계층에 설치한다.
FROM toolchain AS browser-dependencies
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-install-project
RUN /app/.venv/bin/python -m playwright install --with-deps --only-shell chromium
RUN apt-get update && apt-get install -y --no-install-recommends fonts-nanum=20200506-1 \
    && rm -rf /var/lib/apt/lists/*

# 실제 Chromium 브라우저 검사는 같은 lock의 Python 3.13 패키지에서만 실행한다.
FROM browser-dependencies AS browser-checks
COPY README.md LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY licenses ./licenses
COPY src ./src
RUN uv sync --locked --no-editable
COPY tests ./tests
COPY docker ./docker
CMD ["/app/.venv/bin/pytest", "tests/e2e", "-x"]

# 구조 worker의 모델·셀 검사는 실제 OCR/구조 의존성이 있는 별도 이미지에서 실행한다.
FROM structure-runtime AS structure-checks
USER root
RUN uv sync --locked --extra ocr --extra structure
COPY tests ./tests
COPY docker ./docker
COPY .env.example .env.local.example ./
USER 10001:10001
CMD ["python", "-m", "pytest", "-p", "no:cacheprovider", "tests/unit"]
