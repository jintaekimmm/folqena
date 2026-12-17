"""
구형 Office 파일(DOC·PPT·XLS)을 LibreOffice로 DOCX·PPTX·XLSX로 바꾼다.

파서 자식 프로세스 안에서 LibreOffice를 화면 없이 실행하고 끝날 때까지 기다린다. 바꾼 파일은 원래
DOCX·PPTX·XLSX와 같은 검사와 변환을 거친다.

업로드한 파일은 신뢰하지 않으므로 다음을 지킨다.
- 문서마다 새 사용자 프로필을 쓰고, 매크로 실행·외부 링크 갱신·외부 주소의 그림 읽기를 끈다.
- 환경 변수는 정해 둔 값만 넘긴다. 메모리·파일 크기·열린 파일 수·시간을 제한한다.
- 부모인 파서 자식이 먼저 끝나면(분석 취소·시간 초과) 커널이 LibreOffice도 끝낸다.
"""

import subprocess
from pathlib import Path

# 원본 확장자별 변환할 확장자와 LibreOffice 내보내기 필터.
CONVERSIONS = {
    ".doc": (".docx", "MS Word 2007 XML"),
    ".ppt": (".pptx", "Impress MS PowerPoint 2007 XML"),
    ".xls": (".xlsx", "Calc MS Excel 2007 XML"),
}
OFFICE_PROGRAM = Path("/usr/lib/libreoffice/program/soffice.bin")
OFFICE_VERSION_PACKAGE = "libreoffice-core-nogui"
CONVERSION_SECONDS = 180
MAX_MEMORY_BYTES = 3 * 1024**3
MAX_CONVERTED_BYTES = 64 * 1024 * 1024
MAX_OPEN_FILES = 256
# LibreOffice가 새 프로필을 준비한 뒤 "다시 실행하라"는 뜻으로 내는 종료 코드.
RESTART_EXIT_CODE = 81

# LibreOffice 설정(registrymodifications.xcu): 경로, 이름, 값.
SECURITY_SETTINGS = (
    ("Office.Common/Security/Scripting", "DisableMacrosExecution", "true"),
    ("Office.Common/Security/Scripting", "MacroSecurityLevel", "3"),
    ("Office.Common/Security/Scripting", "BlockUntrustedRefererLinks", "true"),
    # 링크 갱신: 2는 "하지 않음"이다.
    ("Office.Writer/Content/Update", "Link", "2"),
    ("Office.Calc/Content/Update", "Link", "2"),
    # 파일을 열 때 수식을 다시 계산하지 않음: 1은 "하지 않음"이다.
    ("Office.Calc/Formula/Load", "OOXMLRecalcMode", "1"),
    ("Office.Calc/Formula/Load", "ODFRecalcMode", "1"),
)


def write_profile(directory: Path) -> None:
    """
    보안 설정만 담은 LibreOffice 사용자 프로필을 만든다.

    :param directory: 새 프로필 경로.
    :return: 없음.
    """

    items = "".join(
        f'<item oor:path="/org.openoffice.{path}"><prop oor:name="{name}" oor:op="fuse">'
        f"<value>{value}</value></prop></item>"
        for path, name, value in SECURITY_SETTINGS
    )
    user = directory / "user"
    user.mkdir(parents=True)
    (user / "registrymodifications.xcu").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<oor:items xmlns:oor="http://openoffice.org/2001/registry" '
        'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
        f'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">{items}</oor:items>',
        encoding="utf-8",
    )


def converter_version() -> str:
    """
    결과에 기록할 LibreOffice 패키지 버전을 읽는다.

    :return: Debian 패키지 버전.
    """

    result = subprocess.run(
        ["dpkg-query", "--show", "--showformat=${Version}", OFFICE_VERSION_PACKAGE],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    return result.stdout


def run_office(command: list[str], directory: Path) -> int:
    """
    LibreOffice를 실행하고 끝날 때까지 기다린다. 파일 내용이 섞일 수 있는 출력은 버린다.

    :param command: 제한을 거는 명령을 포함한 전체 명령.
    :param directory: 임시 파일과 글꼴 캐시를 둘 폴더.
    :return: 종료 코드.
    :raises ValueError: 시간을 넘으면 OFFICE_CONVERSION_TIMEOUT.
    """

    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={"HOME": str(directory), "TMPDIR": str(directory), "LANG": "C.UTF-8"},
            timeout=CONVERSION_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ValueError("OFFICE_CONVERSION_TIMEOUT") from None

    return result.returncode


def convert_legacy_office(input_path: Path) -> Path:
    """
    구형 Office 파일을 같은 폴더 아래 새 폴더에 변환한다.

    폴더는 worker가 문서마다 만들고 지우는 임시 디렉터리이므로 여기서 지우지 않는다.

    :param input_path: 원본 경로(.doc, .ppt, .xls).
    :return: 변환한 파일 경로.
    :raises ValueError: LibreOffice가 없으면 OFFICE_CONVERTER_UNAVAILABLE, 시간을 넘으면
        OFFICE_CONVERSION_TIMEOUT, 파일을 만들지 못하면(암호·손상) OFFICE_CONVERSION_FAILED.
    """

    if not OFFICE_PROGRAM.is_file():
        raise ValueError("OFFICE_CONVERTER_UNAVAILABLE")

    extension, export_filter = CONVERSIONS[input_path.suffix.lower()]
    directory = input_path.parent / "converted"
    profile = directory / "profile"
    write_profile(profile)

    command = [
        "setpriv",
        "--pdeathsig=KILL",
        "prlimit",
        f"--as={MAX_MEMORY_BYTES}",
        f"--fsize={MAX_CONVERTED_BYTES}",
        f"--nofile={MAX_OPEN_FILES}",
        str(OFFICE_PROGRAM),
        f"-env:UserInstallation={profile.as_uri()}",
        "--headless",
        "--norestore",
        "--nolockcheck",
        "--nodefault",
        "--convert-to",
        f"{extension[1:]}:{export_filter}",
        "--outdir",
        str(directory),
        str(input_path),
    ]
    if run_office(command, directory) == RESTART_EXIT_CODE:
        run_office(command, directory)

    # 열지 못한 파일도 종료 코드는 0이므로 결과 파일이 있는지로 판단한다.
    converted = directory / input_path.with_suffix(extension).name
    if not converted.is_file() or converted.stat().st_size == 0:
        raise ValueError("OFFICE_CONVERSION_FAILED")

    return converted
