import ast
from pathlib import Path

import pytest

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src"


@pytest.mark.parametrize(
    ("package", "forbidden"),
    [
        ("api", ("worker",)),
        ("worker", ("api", "fastapi", "starlette")),
        ("domain", ("api", "worker", "fastapi", "starlette")),
    ],
)
def test_shared_code_does_not_depend_on_application_packages(
    package: str,
    forbidden: tuple[str, ...],
) -> None:
    """
    API와 워커가 공통 domain을 사용하며 반대 방향의 의존성이 생기지 않는지 검사한다.

    :param package: import 방향을 검사할 소스 패키지 이름.
    :param forbidden: 해당 패키지가 참조하면 안 되는 최상위 모듈 이름.
    :return: 없음.
    """

    for path in (SOURCE_ROOT / package).rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            else:
                continue

            for module in modules:
                assert module.split(".")[0] not in forbidden, (path, module)
