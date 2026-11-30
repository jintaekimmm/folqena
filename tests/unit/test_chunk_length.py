"""
청킹 길이 측정 함수가 고정 SHA256의 토크나이저 파일만 읽고 특수 토큰 없이 토큰 수를 세는지 검사한다.

실제 BGE-M3 토크나이저 대신 테스트 안에서 만든 작은 단어 단위 토크나이저 파일을 쓴다.
"""

from pathlib import Path

import pytest
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import Whitespace
from tokenizers.processors import TemplateProcessing

from worker.chunk_length import TokenizerFileError, file_sha256, load_token_measure


def write_tokenizer(directory: Path) -> Path:
    """
    시작·끝 특수 토큰을 붙이는 단어 단위 토크나이저를 파일로 저장한다.

    :param directory: 파일을 쓸 임시 폴더.
    :return: 저장한 tokenizer.json 경로.
    """

    vocabulary = {"[UNK]": 0, "<s>": 1, "</s>": 2, "지방세": 3, "징수": 4, "실적": 5}
    tokenizer = Tokenizer(WordLevel(vocabulary, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = Whitespace()
    tokenizer.post_processor = TemplateProcessing(
        single="<s> $A </s>", special_tokens=[("<s>", 1), ("</s>", 2)]
    )
    tokenizer.enable_truncation(max_length=3)

    path = directory / "tokenizer.json"
    tokenizer.save(str(path))

    return path


def test_measure_counts_tokens_without_special_tokens_or_truncation(tmp_path: Path) -> None:
    """
    특수 토큰을 빼고, 파일에 저장된 자르기 설정과 상관없이 전체 토큰 수를 세는지 확인한다.

    :param tmp_path: pytest가 만드는 임시 폴더.
    :return: 없음.
    """

    path = write_tokenizer(tmp_path)
    measure = load_token_measure(path, file_sha256(path))

    assert measure("지방세 징수 실적") == 3
    assert measure("지방세 징수 실적 지방세 징수 실적") == 6
    assert measure("") == 0


def test_measure_rejects_missing_file_and_sha256_mismatch(tmp_path: Path) -> None:
    """
    파일이 없거나 SHA256이 고정값과 다르면 안정적인 오류 코드로 거부하는지 확인한다.

    :param tmp_path: pytest가 만드는 임시 폴더.
    :return: 없음.
    """

    with pytest.raises(TokenizerFileError, match="TOKENIZER_FILE_MISSING"):
        load_token_measure(tmp_path / "missing.json", "0" * 64)

    path = write_tokenizer(tmp_path)
    with pytest.raises(TokenizerFileError, match="TOKENIZER_SHA256_MISMATCH"):
        load_token_measure(path, "0" * 64)
