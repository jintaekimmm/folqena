import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_compose_has_no_public_database_and_nonroot_runtime() -> None:
    """
    DB 비공개·컨테이너 제한·env 주입·외부 네트워크 계약을 검사한다.

    :return: 없음.
    """

    config = yaml.safe_load((ROOT / "docker/compose.yaml").read_text(encoding="utf-8"))
    services = config["services"]

    assert "ports" not in services["postgres"]

    for name in ("api", "mcp", "worker", "migrate"):
        service = services[name]

        assert service["read_only"] is True
        assert service["cap_drop"] == ["ALL"]
        assert "ports" not in service

    assert services["migrate"]["restart"] == "no"
    assert "secrets" not in config
    assert "DB_MIGRATION_PASSWORD" not in services["api"]["environment"]

    for variable in ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USERNAME", "DB_PASSWORD"):
        assert (
            services["migrate"]["environment"][variable] == services["api"]["environment"][variable]
        )

    assert "API_ACCESS_TOKEN" not in services["worker"]["environment"]
    assert services["migrate"]["environment"]["DOCUMENTS_ENABLED"] == "false"
    assert services["postgres"]["environment"]["POSTGRES_USER"] == "${DB_USERNAME:?Set DB_USERNAME}"
    assert services["proxy"]["ports"] == ["${HTTPS_PORT:?Set HTTPS_PORT}:8443"]
    assert services["api"]["environment"]["DB_PASSWORD"] == "${DB_PASSWORD:?Set DB_PASSWORD}"
    assert config["networks"]["folqena"] == {"external": True, "name": "folqena-net"}


RESOURCE_DEFAULTS = {
    "api": ("${API_MEM_LIMIT:-512m}", "${API_CPUS:-1.0}"),
    "mcp": ("${MCP_MEM_LIMIT:-256m}", "${MCP_CPUS:-1.0}"),
    "worker": ("${WORKER_MEM_LIMIT:-6g}", "${WORKER_CPUS:-1.0}"),
    "postgres": ("${POSTGRES_MEM_LIMIT:-1g}", "${POSTGRES_CPUS:-1.0}"),
    "garage": ("${GARAGE_MEM_LIMIT:-512m}", "${GARAGE_CPUS:-0.5}"),
    "gateway": ("${GATEWAY_MEM_LIMIT:-1g}", "${GATEWAY_CPUS:-1.0}"),
    "model-server": ("${MODEL_MEM_LIMIT:-6g}", "${MODEL_CPUS:-4.0}"),
    "opensearch": ("${OPENSEARCH_MEM_LIMIT:-6g}", "${OPENSEARCH_CPUS:-4.0}"),
    "proxy": ("${PROXY_MEM_LIMIT:-128m}", "${PROXY_CPUS:-0.5}"),
}


def test_long_running_service_limits_are_env_configurable_with_previous_defaults() -> None:
    """
    상시 서비스의 메모리·CPU 상한과 OpenSearch 힙이 env로 바뀌고, 값을 비우면 이전 고정값이 되는지
    compose 파일 글자로 확인한다. OCR·구조 worker overlay도 같은 변수를 쓴다(기본 CPU 2.0).

    :return: 없음.
    """

    config = yaml.safe_load((ROOT / "docker/compose.yaml").read_text(encoding="utf-8"))
    services = config["services"]

    for name, (memory, cpus) in RESOURCE_DEFAULTS.items():
        assert services[name]["mem_limit"] == memory
        assert services[name]["cpus"] == cpus

    heap = services["opensearch"]["environment"]["OPENSEARCH_JAVA_OPTS"]
    assert heap == "-Xms${OPENSEARCH_HEAP:-2g} -Xmx${OPENSEARCH_HEAP:-2g}"

    for overlay in ("docker/compose.ocr-worker.yaml", "docker/compose.structure.yaml"):
        worker = yaml.safe_load((ROOT / overlay).read_text(encoding="utf-8"))["services"]["worker"]
        assert worker["mem_limit"] == "${WORKER_MEM_LIMIT:-6g}"
        assert worker["cpus"] == "${WORKER_CPUS:-2.0}"


def test_wrapper_rejects_invalid_selector_before_docker() -> None:
    """
    잘못된 환경 이름이 Docker 실행 전에 거부되는지 검증한다.

    :return: 없음.
    """

    result = subprocess.run(
        [str(ROOT / "docker/compose"), "DEV", "config"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert "Usage:" in result.stderr


def test_wrapper_selects_each_environment_and_preserves_project_isolation(tmp_path: Path) -> None:
    """
    실제 Docker 대신 명령 기록 도구로 환경 파일·프로젝트 선택과 override 거부를 검증한다.

    :param tmp_path: pytest가 제공하는 테스트 전용 임시 디렉터리.
    :return: 없음.
    """

    import os
    import shutil

    scripts = tmp_path / "docker"
    scripts.mkdir()
    wrapper = scripts / "compose"
    shutil.copy2(ROOT / "docker/compose", wrapper)
    binary = tmp_path / "bin"
    binary.mkdir()
    docker = binary / "docker"
    docker.write_text('#!/bin/sh\nprintf "%s\\n" "$APP_ENV" "$@"\n', encoding="utf-8")
    docker.chmod(0o755)
    environment = dict(os.environ, PATH=str(binary) + os.pathsep + os.environ["PATH"])

    for selector, filename, project in (
        ("LOCAL", ".env.local", "folqena-local"),
        ("DEVELOPMENT", ".env.dev", "folqena-development"),
        ("PRODUCTION", ".env", "folqena-production"),
    ):
        (tmp_path / filename).touch()
        result = subprocess.run(
            [str(wrapper), selector, "config", "--quiet"],
            env=environment,
            capture_output=True,
            text=True,
            check=True,
        )
        arguments = result.stdout.splitlines()

        assert arguments[0] == selector
        assert arguments[arguments.index("--env-file") + 1] == filename
        assert arguments[arguments.index("--project-name") + 1] == project

    override = subprocess.run(
        [str(wrapper), "LOCAL", "-punsafe", "config"],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert override.returncode == 2


def test_gpu_overlay_is_optional_and_invalid_values_are_rejected(tmp_path: Path) -> None:
    """
    CPU 기본 명령에는 GPU 예약이 없고 true일 때만 NVIDIA overlay를 선택하는지 검사한다.

    :param tmp_path: pytest가 제공한 임시 프로젝트 경로.
    :return: 없음.
    """

    import os
    import shutil

    directory = tmp_path / "docker"
    directory.mkdir()
    wrapper = directory / "compose"
    shutil.copy2(ROOT / "docker/compose", wrapper)
    binary = tmp_path / "bin"
    binary.mkdir()
    docker = binary / "docker"
    docker.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n', encoding="utf-8")
    docker.chmod(0o755)
    environment = dict(os.environ, PATH=str(binary) + os.pathsep + os.environ["PATH"])
    environment.pop("GPU_ENABLED", None)

    for value in ("false", "true", "invalid"):
        (tmp_path / ".env.local").write_text(f"GPU_ENABLED={value}\n", encoding="utf-8")
        result = subprocess.run(
            [str(wrapper), "LOCAL", "--profile", "models", "config"],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

        if value == "invalid":
            assert result.returncode == 2
        else:
            assert result.returncode == 0
            assert ("docker/compose.gpu.yaml" in result.stdout) == (value == "true")

    base = yaml.safe_load((ROOT / "docker/compose.yaml").read_text())
    overlay = yaml.safe_load((ROOT / "docker/compose.gpu.yaml").read_text())
    assert base["services"]["model-server"]["profiles"] == ["models"]
    assert "deploy" not in base["services"]["model-server"]
    assert overlay["services"]["model-server"]["deploy"]["resources"]["reservations"][
        "devices"
    ] == [{"driver": "nvidia", "count": 1, "capabilities": ["gpu"]}]


def test_profiled_services_only_depend_on_services_enabled_with_them() -> None:
    """
    프로필이 있는 서비스는 프로필이 없거나 같은 프로필을 가진 서비스에만 의존하는지 확인한다.

    그렇지 않으면 그 프로필만 켰을 때 "depends on undefined service"로 compose 구성 전체가 실패한다
    (예: tools 프로필의 gateway-init가 gateway 프로필의 gateway에 의존했던 경우).

    :return: 없음.
    """

    services = yaml.safe_load((ROOT / "docker/compose.yaml").read_text())["services"]
    broken: list[str] = []

    for name, service in services.items():
        profiles = set(service.get("profiles", []))
        if not profiles:
            continue

        for dependency in service.get("depends_on", {}):
            dependency_profiles = set(services[dependency].get("profiles", []))
            if dependency_profiles and not dependency_profiles & profiles:
                broken.append(f"{name}->{dependency}")

    assert broken == []
