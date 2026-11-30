"""
청킹 정책의 길이 단위인 BGE-M3 토큰 수를 재는 측정 함수를 만든다.

임베딩 모델(BAAI/bge-m3, 고정 revision)의 tokenizer.json을
명시적인 준비 절차로 받은 파일에서 읽는다.
실행 중에 내려받지 않는다. 파일의 SHA256이 고정값과 다르면 측정 함수를 만들지 않고 예외를 던진다.
토큰 수는 특수 토큰(<s>, </s>) 없이 세고, 자르기와 패딩은 끈다.
"""

import hashlib
from pathlib import Path

from tokenizers import Tokenizer

from worker.chunking import LengthMeasure

# BAAI/bge-m3 revision 5617a9f61b028005a4858fdac845db406aefb181의 onnx/tokenizer.json.
# 청킹 길이를 정한 검색 평가에서 쓴 파일과 같다.
EMBEDDING_TOKENIZER_SHA256 = "6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790"


class TokenizerFileError(ValueError):
    """
    토크나이저 파일이 없거나 고정 SHA256과 다를 때 안정적인 오류 코드로 알린다.
    """


def file_sha256(path: Path) -> str:
    """
    파일의 SHA256을 계산한다.

    :param path: 대상 파일.
    :return: 16진수 SHA256.
    """

    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)

    return digest.hexdigest()


def load_token_measure(
    tokenizer_path: Path, expected_sha256: str = EMBEDDING_TOKENIZER_SHA256
) -> LengthMeasure:
    """
    고정 토크나이저 파일을 검증해 읽고, 문구의 토큰 수를 반환하는 측정 함수를 만든다.

    :param tokenizer_path: 준비 절차로 받은 tokenizer.json 경로.
    :param expected_sha256: 파일이 가져야 하는 SHA256.
    :return: 특수 토큰 없이 토큰 수를 세는 함수.
    :raises TokenizerFileError: 파일이 없거나(TOKENIZER_FILE_MISSING) SHA256이 다른 경우
        (TOKENIZER_SHA256_MISMATCH).
    """

    if not tokenizer_path.is_file():
        raise TokenizerFileError("TOKENIZER_FILE_MISSING")

    if file_sha256(tokenizer_path) != expected_sha256:
        raise TokenizerFileError("TOKENIZER_SHA256_MISMATCH")

    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    tokenizer.no_truncation()
    tokenizer.no_padding()

    def token_count(text: str) -> int:
        """
        특수 토큰 없이 문구의 토큰 수를 센다.

        :param text: 길이를 잴 문구.
        :return: 토큰 수.
        """

        return len(tokenizer.encode(text, add_special_tokens=False).ids)

    return token_count
