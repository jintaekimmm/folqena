"""
합성 DOCX·PPTX·XLSX를 검사 이미지의 LibreOffice로 저장해 DOC·PPT·XLS를 만든다.
"""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from worker.legacy_office import OFFICE_PROGRAM, RESTART_EXIT_CODE

SAVE_FILTERS = {
    ".doc": (".docx", "MS Word 97"),
    ".ppt": (".pptx", "MS PowerPoint 97"),
    ".xls": (".xlsx", "MS Excel 97"),
}


def make_legacy_office(suffix: str, content: bytes) -> bytes:
    """
    새 형식 파일을 구형 형식으로 저장한다.

    :param suffix: 만들 확장자(.doc, .ppt, .xls).
    :param content: 같은 종류의 DOCX·PPTX·XLSX bytes.
    :return: 구형 Office 파일 bytes.
    """

    source_suffix, save_filter = SAVE_FILTERS[suffix]
    with TemporaryDirectory() as directory:
        source = Path(directory) / f"source{source_suffix}"
        source.write_bytes(content)
        command = [
            str(OFFICE_PROGRAM),
            f"-env:UserInstallation={(Path(directory) / 'profile').as_uri()}",
            "--headless",
            "--convert-to",
            f"{suffix[1:]}:{save_filter}",
            "--outdir",
            directory,
            str(source),
        ]
        result = subprocess.run(command, capture_output=True, check=False, timeout=120)
        if result.returncode == RESTART_EXIT_CODE:
            subprocess.run(command, capture_output=True, check=True, timeout=120)

        return source.with_suffix(suffix).read_bytes()
