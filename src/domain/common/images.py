"""
PNG/JPEG 형식·프레임·픽셀 수를 검사하고 EXIF 방향을 적용한 RGB 이미지를 반환한다.
"""

import warnings
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from domain.common.ooxml import InvalidDocument

MAX_IMAGE_PIXELS = 12000000


def open_document_image(content: bytes) -> Image.Image:
    """
    헤더 상한을 확인한 뒤 이미지 한 장만 디코딩한다. 반환 이미지는 호출자가 닫는다.

    :param content: 업로드 크기 제한 안의 PNG/JPEG 원본.
    :return: 방향을 정규화한 새 RGB 이미지.
    :raises InvalidDocument: 미지원·손상·다중 프레임·픽셀 상한 초과인 경우.
    """

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(content)) as source:
                if source.format not in ("PNG", "JPEG"):
                    raise InvalidDocument("UNSUPPORTED_FILE_TYPE")

                if source.width * source.height > MAX_IMAGE_PIXELS:
                    raise InvalidDocument("IMAGE_SIZE_LIMIT")

                if getattr(source, "n_frames", 1) != 1:
                    raise InvalidDocument("IMAGE_MULTIFRAME_NOT_SUPPORTED")

                with ImageOps.exif_transpose(source) as oriented:
                    if "A" in oriented.getbands() or "transparency" in oriented.info:
                        with (
                            oriented.convert("RGBA") as rgba,
                            Image.new("RGBA", oriented.size, "white") as background,
                        ):
                            background.alpha_composite(rgba)
                            image = background.convert("RGB")
                    else:
                        image = oriented.convert("RGB")

                    image.info.clear()
                    return image
    except (Image.DecompressionBombWarning, Image.DecompressionBombError):
        raise InvalidDocument("IMAGE_SIZE_LIMIT") from None
    except (UnidentifiedImageError, OSError, SyntaxError):
        raise InvalidDocument("INVALID_IMAGE") from None
