"""
별도 Linux 프로세스에서 PDF 페이지 또는 PNG/JPEG를 PNG로 렌더한다.
OCR·외부 링크는 실행하지 않는다.
"""

import resource
import sys
from contextlib import closing
from pathlib import Path

import pypdfium2 as pdfium

from domain.common.images import open_document_image

MAX_PREVIEW_BYTES = 5 * 1024 * 1024


def render(input_path: Path, output_path: Path, page_no: int) -> None:
    """
    PDF의 선택한 한 페이지 또는 단일 PNG/JPEG를 긴 변 1600픽셀 이내로 렌더한다.

    :param input_path: 권한/checksum 확인 후 전용 임시 디렉터리에 기록한 원본.
    :param output_path: 같은 디렉터리의 PNG 출력 경로.
    :param page_no: 1부터 시작하는 페이지 번호.
    :return: 없음.
    :raises ValueError: 페이지 번호·페이지 수·페이지 크기가 제한을 넘는 경우.
    """

    content = input_path.read_bytes()
    if not content.startswith(b"%PDF-"):
        if page_no != 1:
            raise ValueError("PREVIEW_PAGE_NOT_FOUND")

        with open_document_image(content) as image:
            image.thumbnail((1600, 1600))
            image.save(output_path, format="PNG")

        return

    with pdfium.PdfDocument(input_path) as document:
        if not 1 <= page_no <= len(document) <= 50:
            raise ValueError("PREVIEW_PAGE_NOT_FOUND")

        with closing(document[page_no - 1]) as page:
            width, height = page.get_size()

            if not 1 <= min(width, height) <= max(width, height) <= 8000:
                raise ValueError("PREVIEW_PAGE_SIZE_LIMIT")

            scale = min(1.5, 1600 / max(width, height))

            with closing(page.render(scale=scale)) as bitmap:
                image = bitmap.to_pil()

                try:
                    image.save(output_path, format="PNG")
                finally:
                    image.close()


def main() -> None:
    """
    CPU 3초·주소 공간 1GB·파일 5MB로 제한하고 예상한 렌더/인자 실패 시 코드 1로 종료한다.

    부모 API는 이 프로세스의 표준 출력/오류를 버리고 고정 HTTP 오류 코드만 반환한다.

    :return: 없음.
    :raises SystemExit: 렌더 또는 인자 검증에 실패한 경우.
    """

    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_PREVIEW_BYTES, MAX_PREVIEW_BYTES))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))

    try:
        if len(sys.argv) != 4:
            raise ValueError("INVALID_ARGUMENTS")

        render(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]))
    except (ValueError, OSError, pdfium.PdfiumError):
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
