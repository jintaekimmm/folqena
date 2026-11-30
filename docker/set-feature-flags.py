"""
LOCAL env 파일(.env.local)의 기능 스위치 값을 지정한 값으로 바꾼다. `docker/setup`이 쓴다.

허용 목록(FEATURE_FLAGS)의 키와 true/false 또는 정해진 값만 받는다.
키가 이미 있으면 마지막 줄의 값을 바꾸고, 없으면 파일 끝에 더한다.
다른 줄·주석·비밀 값은 그대로 두고 출력하지 않는다.
바뀐 키 이름만 출력한다. 잘못된 인자면 종료 코드 2, 파일이 없으면 1로 끝난다.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env.local"
BOOLEAN_VALUES = ("true", "false")
FEATURE_FLAGS: dict[str, tuple[str, ...]] = {
    "DOCUMENTS_ENABLED": BOOLEAN_VALUES,
    "OCR_ENABLED": BOOLEAN_VALUES,
    "PDF_PARSER": ("pdfium", "docling"),
    "SEARCH_INDEXING_ENABLED": BOOLEAN_VALUES,
    "SEARCH_ENABLED": BOOLEAN_VALUES,
    "ANSWERS_ENABLED": BOOLEAN_VALUES,
    # 외부 모델 제공자(OpenAI·Claude 등) 선택 허용.
    # 문서 내용이 외부로 나가므로 설치할 때 명시적으로만 켠다.
    "GATEWAY_ALLOW_EXTERNAL_UPSTREAM": BOOLEAN_VALUES,
}


def parse_assignments(arguments: list[str]) -> dict[str, str]:
    """
    `KEY=VALUE` 인자들을 허용 목록으로 검증해 사전으로 만든다.

    :param arguments: 명령 인자 목록.
    :return: 키별 새 값.
    :raises ValueError: 형식이 틀리거나 허용 목록 밖의 키·값인 경우(INVALID_FEATURE_FLAG).
    """

    assignments: dict[str, str] = {}
    for argument in arguments:
        name, separator, value = argument.partition("=")
        if not separator or value not in FEATURE_FLAGS.get(name, ()):
            raise ValueError("INVALID_FEATURE_FLAG")

        assignments[name] = value

    return assignments


def apply_assignments(lines: list[str], assignments: dict[str, str]) -> tuple[list[str], list[str]]:
    """
    env 줄 목록에 새 값을 반영한다.

    같은 키가 여러 줄이면 마지막 줄만 바꾼다(dotenv는 마지막 값을 쓴다).

    :param lines: 기존 파일 줄(줄바꿈 제외).
    :param assignments: 키별 새 값.
    :return: 바꾼 줄 목록과 값이 실제로 바뀌거나 새로 더한 키 이름 목록.
    """

    updated = list(lines)
    changed: list[str] = []

    for name, value in assignments.items():
        positions = [index for index, line in enumerate(updated) if line.startswith(f"{name}=")]
        new_line = f"{name}={value}"
        if not positions:
            updated.append(new_line)
            changed.append(name)
            continue

        last = positions[-1]
        if updated[last] != new_line:
            updated[last] = new_line
            changed.append(name)

    return updated, changed


def main() -> int:
    """
    인자를 검증하고 .env.local을 고쳐 쓴다. 파일 권한은 기존 값을 유지한다.

    :return: 종료 코드(성공 0, 파일 없음 1, 잘못된 인자 2).
    """

    try:
        assignments = parse_assignments(sys.argv[1:])
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2

    if not assignments:
        print("Usage: set-feature-flags.py KEY=VALUE ...", file=sys.stderr)
        return 2

    if not ENV_FILE.is_file():
        print("LOCAL_ENV_FILE_MISSING", file=sys.stderr)
        return 1

    lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    updated, changed = apply_assignments(lines, assignments)

    if changed:
        ENV_FILE.write_text("\n".join(updated) + "\n", encoding="utf-8")

    print("changed: " + (", ".join(changed) if changed else "none"))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
