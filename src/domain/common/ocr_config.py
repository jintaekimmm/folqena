"""
worker의 OCR 실행 장치·모델 경로·감지 입력 크기 설정을 프로세스 환경 변수에서 읽는다.
"""

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class OCRSettings(BaseSettings):
    """
    OCR 전용 환경 변수만 검증한다. 알 수 없는 OCR_ 변수는 무시한다.
    """

    model_config = SettingsConfigDict(env_prefix="OCR_", extra="ignore")
    device: Literal["cpu", "cuda"] = "cpu"
    models_path: Path = Path("/models")
    max_side: int = Field(default=3072, ge=512, le=3072)
