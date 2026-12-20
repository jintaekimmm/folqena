"""
문서 worker가 쓰는 RapidOCR 모델 파일을 검증하고,
ONNX Runtime(CPU)으로 글자를 인식하는 엔진과 입출력 모델을 정의한다.
"""

import hashlib
import json
import platform
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Self

import numpy as np
import numpy.typing as npt
from pydantic import BaseModel, ConfigDict, Field, model_validator

from domain.common.ooxml import InvalidDocument
from domain.common.symbol_spacing import SPACING_POLICY, restore_symbol_spaces

if TYPE_CHECKING:
    from rapidocr import RapidOCR

RAPID_VERSION = "3.10.0"
ORT_VERSION = "1.32.0"
MODEL_RELEASE = "v3.10.0"
# 감지는 PP-OCRv6 small, 인식은 한국어 PP-OCRv5 mobile이다(v6에는 한국어 전용 인식 모델이 없다).
MODEL_SHA256 = {
    "detection": "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
    "recognition": "cd6e2ea50f6943ca7271eb8c56a877a5a90720b7047fe9c41a2e541a25773c9b",
}
# Mac LOCAL은 CPU만 허용하고 CUDA는 Linux NVIDIA 배포 시험에서만 선택한다.
DEVICE_PROVIDERS = {
    "cpu": "CPUExecutionProvider",
    "cuda": "CUDAExecutionProvider",
}


class OCRLine(BaseModel):
    """
    원본 이미지 좌표의 OCR 문구·유한 신뢰도·변경 전 근거를 검증한다.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    text: str = Field(min_length=0, max_length=10000)
    confidence: float = Field(ge=0, le=1)
    polygon: list[tuple[float, float]] = Field(min_length=4, max_length=4)
    original_text: str | None = None
    original_confidence: float | None = Field(default=None, ge=0, le=1)
    # 기호 뒤 실제 간격으로 공백을 넣기 전의 모델 출력. 공백을 넣지 않은 줄은 None이다.
    unspaced_text: str | None = Field(default=None, max_length=10000)


class OCRResponse(BaseModel):
    """
    검증한 OCR 행과 설정 장치·등록된 세션 provider·모델 지문을 전달한다.
    """

    model_config = ConfigDict(extra="forbid")
    lines: list[OCRLine] = Field(max_length=2000)
    device: Literal["cpu", "cuda"]
    providers: dict[str, list[str]]
    model_sha256: dict[str, str]
    rapidocr: str
    onnxruntime: str
    # 결과 metadata에 적용한 공백 복원 정책을 기록한다.
    spacing_policy: Literal["symbol_gap_v2"]

    @model_validator(mode="after")
    def validate_providers(self) -> Self:
        """
        장치 이름과 세션 provider가 다르거나 인식 행의 실행 근거가 없는 응답을 거부한다.

        :return: 등록된 provider와 요청 장치가 일치하는 응답.
        :raises ValueError: provider 누락·CPU 대체·인식 세션 누락인 경우.
        """

        if not self.providers or set(self.providers) - {"detection", "recognition"}:
            raise ValueError("OCR_PROVIDER_RESPONSE_INVALID")

        if any(
            not value or value[0] != DEVICE_PROVIDERS[self.device]
            for value in self.providers.values()
        ):
            raise ValueError("OCR_PROVIDER_RESPONSE_MISMATCH")

        if self.device == "cpu" and any(
            value != ["CPUExecutionProvider"] for value in self.providers.values()
        ):
            raise ValueError("OCR_CPU_PROVIDER_REQUIRED")

        if self.lines and "recognition" not in self.providers:
            raise ValueError("OCR_RECOGNITION_PROVIDER_MISSING")

        return self


def verify_ocr_models(models: Path) -> dict[str, str]:
    """
    명시적으로 준비한 ONNX 파일이 고정 release와 알려진 모델 SHA256에 일치하는지 확인한다.

    :param models: 읽기 전용 detection/recognition 모델 디렉터리.
    :return: 검증한 모델별 SHA256.
    :raises InvalidDocument: 모델 미준비·release·체크섬 불일치인 경우.
    """

    expected = dict(MODEL_SHA256)
    try:
        manifest = json.loads((models / "manifest.json").read_text())
        for name, checksum in expected.items():
            item = manifest[name]
            if item["revision"] != MODEL_RELEASE or item["sha256"]["model.onnx"] != checksum:
                raise InvalidDocument("OCR_MODEL_REVISION_MISMATCH")

            actual = hashlib.sha256((models / name / "model.onnx").read_bytes()).hexdigest()
            if actual != checksum:
                raise InvalidDocument("OCR_MODEL_CHECKSUM_MISMATCH")
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        raise InvalidDocument("OCR_MODELS_NOT_PROVISIONED") from None

    return expected


class RapidEngine:
    """
    고정 모델과 지정 provider를 사용하는 RapidOCR 한 개를 소유하고 동시 추론을 거부한다.
    """

    def __init__(
        self,
        models: Path,
        device: Literal["cpu", "cuda"] = "cpu",
        max_side: int = 3072,
    ) -> None:
        """
        모델과 provider를 검증한 뒤 오프라인 추론 설정을 준비한다.

        :param models: 고정 ONNX 모델 디렉터리.
        :param device: cpu/cuda 중 명시적으로 선택한 실행 장치.
        :param max_side: 모델 감지 입력의 최대 한 변 길이.
        :return: 없음.
        :raises InvalidDocument: 모델 또는 지정 provider를 사용할 수 없는 경우.
        """

        if platform.system() == "Darwin" and device != "cpu":
            raise InvalidDocument("MACOS_OCR_REQUIRES_CPU")

        import importlib.metadata

        import cv2
        import onnxruntime as ort

        if device == "cuda":
            ort.preload_dlls(directory="")

        self.checksums = verify_ocr_models(models)
        cv2.setNumThreads(1)

        if (
            device not in DEVICE_PROVIDERS
            or DEVICE_PROVIDERS[device] not in ort.get_available_providers()
        ):
            raise InvalidDocument("OCR_PROVIDER_UNAVAILABLE")

        self.device = device
        self.max_side = max_side
        self.expected_provider = DEVICE_PROVIDERS[device]
        self.rapid_version = importlib.metadata.version("rapidocr")
        self.ort_version = ort.__version__

        if self.rapid_version != RAPID_VERSION or self.ort_version != ORT_VERSION:
            raise InvalidDocument("OCR_RUNTIME_VERSION_MISMATCH")

        self.lock = threading.Lock()
        self._model: RapidOCR | None = None
        self.params: dict[str, object] = {
            "Global.use_cls": False,
            "Global.text_score": 0.0,
            "Global.use_preprocess_img": False,
            "Global.use_vertical_padding": False,
            "Global.log_level": "error",
            "Global.max_side_len": 3072,
            "Det.model_path": str(models / "detection/model.onnx"),
            "Rec.model_path": str(models / "recognition/model.onnx"),
            "Rec.lang_type": "korean",
            "Rec.rec_img_shape": [3, 48, 320],
            "Rec.rec_batch_num": 1,
            "Det.limit_side_len": max_side,
            "Det.mean": [0.485, 0.456, 0.406],
            "Det.std": [0.229, 0.224, 0.225],
            "Det.limit_type": "max",
            "Det.thresh": 0.2,
            "Det.box_thresh": 0.4,
            "Det.unclip_ratio": 1.5,
            "Det.use_dilation": False,
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            "EngineConfig.onnxruntime.use_coreml": False,
            "EngineConfig.onnxruntime.use_cuda": device == "cuda",
            "EngineConfig.onnxruntime.use_dml": False,
            "EngineConfig.onnxruntime.use_cann": False,
            "EngineConfig.onnxruntime.cuda_ep_cfg.gpu_mem_limit": 2147483648,
            "EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search": "HEURISTIC",
        }

    def recognize(
        self, image: npt.NDArray[np.uint8], recognition_only: bool = False, max_side: int = 3072
    ) -> OCRResponse:
        """
        BGR 이미지 한 장을 읽고 요청 provider에서 CPU로 대체된 세션은 실패로 처리한다.

        :param image: 호출자가 크기를 검증한 BGR 이미지.
        :param recognition_only: True이면 감지 없이 행 인식만 실행한다.
        :param max_side: 감지 입력의 최대 한 변 길이.
        :return: 원본 좌표의 행과 실제 세션 provider를 포함한 응답.
        :raises InvalidDocument: 동시 추론·응답·provider 검증에 실패한 경우.
        """

        if max_side != self.max_side:
            raise InvalidDocument("OCR_CONFIG_INVALID")

        if not self.lock.acquire(blocking=False):
            raise InvalidDocument("OCR_BUSY")

        try:
            from rapidocr import ModelType, OCRVersion, RapidOCR

            if self._model is None:
                params = dict(self.params)
                params.update(
                    {
                        "Det.ocr_version": OCRVersion.PPOCRV6,
                        "Rec.ocr_version": OCRVersion.PPOCRV5,
                        "Det.model_type": ModelType.SMALL,
                        "Rec.model_type": ModelType.MOBILE,
                    }
                )
                self._model = RapidOCR(params=params)

            result = self._model(
                image, use_det=not recognition_only, use_cls=False, use_rec=True, text_score=0.0
            )
            lines = []
            if result.txts is not None:
                if result.scores is None or len(result.txts) != len(result.scores):
                    raise InvalidDocument("OCR_INVALID_RESULT")

                height, width = image.shape[:2]
                for index, (text, confidence) in enumerate(
                    zip(result.txts, result.scores, strict=True)
                ):
                    polygon = (
                        [(0, 0), (width, 0), (width, height), (0, height)]
                        if recognition_only
                        else result.boxes[index].tolist()
                    )
                    spaced = restore_symbol_spaces(self._model, image, polygon, text)
                    if spaced is None:
                        lines.append(OCRLine(text=text, confidence=confidence, polygon=polygon))
                    else:
                        lines.append(
                            OCRLine(
                                text=spaced,
                                confidence=confidence,
                                polygon=polygon,
                                unspaced_text=text,
                            )
                        )

            providers = {}
            # 3.10.0의 det/rec 세션 속성은 고정 버전 계약 검사로 확인한다.
            for name, component in (
                ("detection", self._model.text_det),
                ("recognition", self._model.text_rec),
            ):
                if component is not None:
                    session = component.session.session
                    actual = session.get_providers()
                    if not actual or actual[0] != self.expected_provider:
                        raise InvalidDocument("OCR_PROVIDER_FALLBACK")

                    if self.device == "cpu" and actual != ["CPUExecutionProvider"]:
                        raise InvalidDocument("OCR_CPU_PROVIDER_REQUIRED")

                    providers[name] = actual
                    if name == "recognition":
                        characters = session.get_modelmeta().custom_metadata_map.get(
                            "character", ""
                        )
                        if not any("가" <= character <= "힣" for character in characters):
                            raise InvalidDocument("OCR_MODEL_DICTIONARY_MISMATCH")

            return OCRResponse(
                lines=lines,
                device=self.device,
                providers=providers,
                model_sha256=self.checksums,
                rapidocr=self.rapid_version,
                onnxruntime=self.ort_version,
                spacing_policy=SPACING_POLICY,
            )
        except InvalidDocument:
            raise
        except Exception as error:
            # 추론 라이브러리의 실패는 빈 성공으로 바꾸지 않는다.
            # 원인 예외를 연결해 두면 파서 실패 로그에 원인의 종류·위치가 남는다.
            # 예외 메시지는 기본으로 남기지 않는다(LOG_EXCEPTION_MESSAGES).
            raise InvalidDocument("OCR_INFERENCE_FAILED") from error
        finally:
            self.lock.release()
