"""
검색 임베딩 모델 KURE-v1과 OpenSearch ML Commons가 쓰는 libtorch를 명시적으로 준비한다.

구조 worker 이미지(torch·transformers·huggingface_hub·httpx·onnxruntime·tokenizers 포함)에서
네트워크를 허용해 실행한다.
ONNX 저장에 쓰는 onnx 패키지는 래퍼가 고정 버전으로 /tmp에만 설치한다.
래퍼는 `docker/prepare-search-models <플랫폼>`이다.
출력 루트는 컨테이너의 /models이며 다음을 만든다.

  kure-v1/source/...         고정 revision 원본(config·가중치·토크나이저, 파일별 SHA256 고정)
  kure-v1/onnx/...           PyTorch 가중치를 변환한 ONNX(model.onnx + model.onnx_data)
  kure-v1/kure-v1-onnx.zip   ML Commons 등록용 zip(입력 상한 512로 자르는 tokenizer.json 포함)
  bge-m3/tokenizer.json      청킹 토큰 수 측정용 토크나이저(BAAI/bge-m3 고정 revision)
  djl/pytorch/...            DJL 캐시 구조의 libtorch 2.5.1(플랫폼별 SHA256 고정)
  manifest.json              파일 SHA256, zip SHA256·크기, 기준 임베딩

KURE-v1 저장소에는 ONNX가 없어 PyTorch 가중치를 변환한다. 변환 결과는 매번 같은 기준 문장에서
임베딩으로 쓰는 CLS 출력을 PyTorch와 비교하고(최대 절대 오차 1e-3) 다르면 실패한다.
모든 토큰 출력의 최대 절대 오차도 기록한다. 512토큰 문장에서는 부동소수 누적 오차로 1e-3 안팎이
되며(출력 크기 약 20), 임베딩에는 쓰지 않는다. 이미 변환한 ONNX가 있으면 다시 변환하지
않고 비교만 한다.
청킹 길이는 BGE-M3 토크나이저로 잰다. KURE-v1은 BGE-M3를 미세조정한 모델이고 두 tokenizer.json은
같은 토큰을 만든다(공개 KDoc 텍스트 431만 개로 확인). 청킹 정책을 바꾸지 않으려고 기존 파일을 쓴다.

이미 있는 파일은 SHA256이 맞으면 다시 받지 않고, 다르면 덮어쓰지 않고 실패한다.
zip은 파일 시각을 고정한다. 기준 임베딩은 zip과 같은 ONNX·토크나이저로 계산하며,
OpenSearch에 등록한 모델의 결과와 비교하는 데 쓴다. 512토큰을 넘는 기준 문장으로 자르기 동작까지
같은지 확인한다.
"""

import argparse
import gzip
import hashlib
import json
import shutil
import zipfile
from pathlib import Path
from urllib.parse import unquote

import httpx
import numpy as np
import onnxruntime
import torch
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer
from transformers import AutoModel

ROOT = Path("/models")
MODEL_KEY = "kure-v1"
MODEL_REPOSITORY = "nlpai-lab/KURE-v1"
MODEL_REVISION = "444abe2a0ef1d6fd226b31de0b94133430b4de8e"
# Hugging Face LFS oid와 같은 값(config.json은 LFS가 아니어서 받은 파일 기준).
MODEL_FILES = {
    "config.json": "852d42e020c7f989c2acaf30fc683b7f768e8c6d1ab17166e835442162bd825d",
    "model.safetensors": "c18156e80caf8ff45eb84a24a853130c3bca03087ccb41b051f86e7556bae02c",
    "tokenizer.json": "fb3c3b93c46fd5a8634e262e1b7de7da11a18b527aa2282b312952b692781dfd",
}
# 청킹 토큰 측정용 토크나이저. worker.chunk_length의 고정 SHA256과 같아야 한다.
MEASURE_TOKENIZER_REPOSITORY = "BAAI/bge-m3"
MEASURE_TOKENIZER_REVISION = "5617a9f61b028005a4858fdac845db406aefb181"
MEASURE_TOKENIZER_FILE = "onnx/tokenizer.json"
MEASURE_TOKENIZER_SHA256 = "6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790"
# OpenSearch 3.9 내장 ONNX 임베딩은 입력을 512토큰에서 자른다. zip의 토크나이저도 같은 값으로 둔다.
MODEL_INPUT_TOKENS = 512
EMBEDDING_DIMENSION = 1024
EXPORT_OPSET = 17
EXPORT_TOLERANCE = 1e-3
ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)

PYTORCH_VERSION = "2.5.1"
DJL_VERSION = "0.31.1"
DJL_BASE_URL = f"https://publish.djl.ai/pytorch/{PYTORCH_VERSION}"
# OpenSearch ML Commons는 두 아키텍처 모두 precxx11 libtorch를 찾는다(x86_64에서 cpu 빌드를 두면
# 배포 때 인터넷 다운로드를 시도하다 읽기 전용 캐시에서 실패한다).
DJL_FLAVORS = {"linux-aarch64": "cpu-precxx11", "linux-x86_64": "cpu-precxx11"}
DJL_INDEX_SHA256 = "c10309390d73cad4eb3d4786b15ede52ef68f1bae3efe6413a7c5abad4790021"
# DJL가 OpenSearch 배포 때 받는 파일과 같은 이름·내용(gzip 해제 후).
DJL_FILES = {
    "linux-aarch64": {
        "0.31.1-libdjl_torch.so": (
            "bae7e0b6655743e63dcc20b845ad4449452fc327a329105c8af539e303da34a7"
        ),
        "libarm_compute-41b9a277.so": (
            "76d7ca36027fa31511a293f04c0ff489b0fde5898e57baac0f150e45a51dc1eb"
        ),
        "libarm_compute_graph-742b7619.so": (
            "211fce6eedb46795239471ed977679305bba8f1ce12fda0a43115735dbbccd2b"
        ),
        "libc10.so": "3cc5e3d6ee91a106deb1604f1db5ca1fc5df1faab4f70528f5325244a12079ed",
        "libgfortran-daac5196.so.5.0.0": (
            "73b06dc7d12c5d4e37fe8ba67aa9ab440bb794e79adff58ae894b3d457e71bd7"
        ),
        "libgomp-f3febf51.so.1.0.0": (
            "4fde0782408fbf601a58292d4cb0797ec8854b2a89d83a80531b09d28e11808b"
        ),
        "libopenblasp-r0-2e4c6a40.3.25.so": (
            "9bffc254ece0be2a9de6482e907cedde4c42beb328834edc64e81d2ea245b438"
        ),
        "libstdc++.so.6": "58d80e2575dd3b0804b6fe9d1c6414995c2d1b8d98abf0fc8793707ba2b1e6b1",
        "libtorch.so": "15400d698531ae0e0e00992ca7a4b2faed9d0d54bcfa9ae827a8a11ee8b49b02",
        "libtorch_cpu.so": "dcf200e7187a8537782577f6fa7fee2fdf1fe70ed0a8170ef8e96cffc859a5cc",
    },
    "linux-x86_64": {
        "0.31.1-libdjl_torch.so": (
            "f6a9019e1b5261034a1833f94214ef41b063e4f6fa7866b8f9e0a0a0f3e66098"
        ),
        "libc10.so": "c665beb1628e43d75669cdadd7e65418accdbcaa4480e7d588958bb1de696c19",
        "libgomp-a34b3233.so.1": "570455c2902d6cc2a7f367703c06dac07495dd7f8a1ed2c8fc4cea628c881b13",
        "libstdc++.so.6": "96a194736910635516c40193128d2df2d7b3c3753456cde40d8b9d4d12684752",
        "libtorch.so": "11b9b3eb1fcad27da8c92b4d3b5811e0b02ff3f726764e153e7ae4246f80dd8e",
        "libtorch_cpu.so": "d0e2bb934f721e3adde68d288a830e2d5f6f06d8554d9ff651ed4645a74f34f6",
    },
}

REFERENCE_TEXTS = (
    "지방세 징수 실적은 전년보다 증가했다.",
    "Annual statistics of local tax revenue.",
    "국립공원 탐방객 수",
)
# 512토큰을 넘는 기준 문장. OpenSearch와 같은 위치에서 잘리는지 확인한다.
LONG_REFERENCE_TEXT = " ".join(REFERENCE_TEXTS * 50)


def sha256(path: Path) -> str:
    """
    파일의 SHA256을 계산한다.

    :param path: 대상 파일.
    :return: 16진수 SHA256.
    """

    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def require_sha256(path: Path, expected: str, code: str) -> None:
    """
    파일의 SHA256이 고정값과 같은지 확인한다.

    :param path: 확인할 파일.
    :param expected: 고정 SHA256.
    :param code: 다를 때 쓸 오류 코드.
    :return: 없음.
    :raises ValueError: SHA256이 다른 경우.
    """

    if sha256(path) != expected:
        raise ValueError(code)


class LastHiddenState(torch.nn.Module):
    """
    인코더를 키워드 인자로 호출해 last_hidden_state만 반환한다. 변환 그래프의 입출력을 고정한다.
    """

    def __init__(self, encoder: torch.nn.Module) -> None:
        """
        변환할 인코더를 하위 모듈로 등록한다.

        :param encoder: Hugging Face XLM-RoBERTa 인코더.
        :return: 없음.
        """

        super().__init__()
        self.encoder = encoder

    def forward(self, input_ids: torch.Tensor, attention_mask: torch.Tensor) -> torch.Tensor:
        """
        토큰 ID와 attention mask로 마지막 은닉 상태를 계산한다.

        :param input_ids: (문장, 토큰) 크기의 토큰 ID.
        :param attention_mask: (문장, 토큰) 크기의 mask.
        :return: (문장, 토큰, 차원) 크기의 마지막 은닉 상태.
        """

        output = self.encoder(input_ids=input_ids, attention_mask=attention_mask)
        hidden: torch.Tensor = output.last_hidden_state

        return hidden


def prepare_model_files() -> Path:
    """
    고정 revision의 KURE-v1 원본과 청킹 측정용 토크나이저를 받아 SHA256을 확인한다.

    :return: KURE-v1 원본 파일을 둔 source 폴더.
    :raises ValueError: 받은 파일이나 기존 파일의 SHA256이 다른 경우.
    """

    source = ROOT / MODEL_KEY / "source"
    for name, expected in MODEL_FILES.items():
        target = source / name
        if not target.exists():
            hf_hub_download(MODEL_REPOSITORY, name, revision=MODEL_REVISION, local_dir=source)

        require_sha256(target, expected, "SEARCH_MODEL_CHECKSUM_MISMATCH")

    measure_source = ROOT / "bge-m3/source"
    measure_file = measure_source / MEASURE_TOKENIZER_FILE

    if not measure_file.exists():
        hf_hub_download(
            MEASURE_TOKENIZER_REPOSITORY,
            MEASURE_TOKENIZER_FILE,
            revision=MEASURE_TOKENIZER_REVISION,
            local_dir=measure_source,
        )

    require_sha256(measure_file, MEASURE_TOKENIZER_SHA256, "SEARCH_TOKENIZER_CHANGED")
    worker_tokenizer = ROOT / "bge-m3/tokenizer.json"

    if not worker_tokenizer.exists():
        worker_tokenizer.write_bytes(measure_file.read_bytes())

    require_sha256(worker_tokenizer, MEASURE_TOKENIZER_SHA256, "SEARCH_TOKENIZER_CHANGED")

    return source


def registration_tokenizer(source: Path) -> bytes:
    """
    원본 tokenizer.json에 OpenSearch와 같은 입력 상한(512토큰, 오른쪽 자르기)을 넣고
    등록 zip에 필요 없는 padding 설정을 뺀 내용을 만든다.

    :param source: 원본 파일 폴더.
    :return: zip에 넣을 tokenizer.json 내용.
    """

    data = json.loads((source / "tokenizer.json").read_text())
    data["truncation"] = {
        "direction": "Right",
        "max_length": MODEL_INPUT_TOKENS,
        "strategy": "LongestFirst",
        "stride": 0,
    }
    data["padding"] = None

    return json.dumps(data, ensure_ascii=False).encode()


def reference_inputs(tokenizer_bytes: bytes) -> tuple[np.ndarray, np.ndarray]:
    """
    기준 문장들을 등록 토크나이저로 잘라 패딩한 입력을 만든다.

    :param tokenizer_bytes: 입력 상한을 넣은 tokenizer.json 내용.
    :return: input_ids와 attention_mask 배열(문장, 토큰).
    """

    tokenizer = Tokenizer.from_str(tokenizer_bytes.decode())
    tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
    encodings = tokenizer.encode_batch([*REFERENCE_TEXTS, LONG_REFERENCE_TEXT])
    ids = np.array([encoding.ids for encoding in encodings], dtype=np.int64)
    mask = np.array([encoding.attention_mask for encoding in encodings], dtype=np.int64)

    return ids, mask


def pytorch_hidden_states(source: Path, ids: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """
    원본 PyTorch 가중치로 기준 입력의 마지막 은닉 상태를 계산한다.

    :param source: 원본 파일 폴더.
    :param ids: 토큰 ID.
    :param mask: attention mask.
    :return: (문장, 토큰, 차원) 마지막 은닉 상태.
    """

    encoder = AutoModel.from_pretrained(source, attn_implementation="eager").eval()
    with torch.no_grad():
        output = encoder(input_ids=torch.tensor(ids), attention_mask=torch.tensor(mask))

    hidden: np.ndarray = output.last_hidden_state.numpy()

    return hidden


def export_onnx(source: Path, target: Path, ids: np.ndarray, mask: np.ndarray) -> None:
    """
    PyTorch 인코더를 last_hidden_state를 출력하는 ONNX로 변환한다.

    torch 변환기는 큰 가중치를 텐서마다 따로 쓰므로 파일 하나(model.onnx_data)로 다시 저장하고
    임시 변환 폴더를 지운다.

    :param source: 원본 파일 폴더.
    :param target: 만들 model.onnx 경로.
    :param ids: 변환 추적에 쓸 토큰 ID.
    :param mask: 변환 추적에 쓸 attention mask.
    :return: 없음.
    """

    # onnx는 이 준비 명령에서만 쓰며 래퍼가 /tmp에 설치한다.
    import onnx

    encoder = AutoModel.from_pretrained(source, attn_implementation="eager").eval()
    exported = target.parent / "export" / "model.onnx"

    if exported.parent.exists():
        shutil.rmtree(exported.parent)

    exported.parent.mkdir(parents=True)
    with torch.no_grad():
        torch.onnx.export(
            LastHiddenState(encoder),
            (torch.tensor(ids), torch.tensor(mask)),
            str(exported),
            input_names=["input_ids", "attention_mask"],
            output_names=["last_hidden_state"],
            dynamic_axes={
                "input_ids": {0: "batch", 1: "sequence"},
                "attention_mask": {0: "batch", 1: "sequence"},
                "last_hidden_state": {0: "batch", 1: "sequence"},
            },
            opset_version=EXPORT_OPSET,
            dynamo=False,
        )

    graph = onnx.load(str(exported), load_external_data=True)
    onnx.save_model(
        graph,
        str(target),
        save_as_external_data=True,
        all_tensors_to_one_file=True,
        location="model.onnx_data",
        size_threshold=1024,
    )
    shutil.rmtree(exported.parent)


def prepare_onnx(source: Path, tokenizer_bytes: bytes) -> tuple[Path, dict[str, float]]:
    """
    ONNX가 없으면 변환하고, 기준 입력에서 ONNX의 CLS 출력이 PyTorch와 같은지 확인한다.

    :param source: 원본 파일 폴더.
    :param tokenizer_bytes: 입력 상한을 넣은 tokenizer.json 내용.
    :return: ONNX 폴더와 PyTorch 대비 오차(CLS 최대 절대 오차, 전체 토큰 최대 절대 오차).
    :raises ValueError: CLS 오차가 허용 범위를 넘는 경우(SEARCH_MODEL_EXPORT_MISMATCH).
    """

    folder = ROOT / MODEL_KEY / "onnx"
    folder.mkdir(parents=True, exist_ok=True)
    ids, mask = reference_inputs(tokenizer_bytes)

    if not (folder / "model.onnx").exists() or not (folder / "model.onnx_data").exists():
        export_onnx(source, folder / "model.onnx", ids, mask)

    session = onnxruntime.InferenceSession(
        str(folder / "model.onnx"), providers=["CPUExecutionProvider"]
    )
    actual = session.run(None, {"input_ids": ids, "attention_mask": mask})[0]
    expected = pytorch_hidden_states(source, ids, mask)
    valid = mask.astype(bool)
    differences = {
        "cls_max_abs": float(np.abs(actual[:, 0, :] - expected[:, 0, :]).max()),
        "all_tokens_max_abs": float(np.abs(actual[valid] - expected[valid]).max()),
    }

    if differences["cls_max_abs"] > EXPORT_TOLERANCE:
        raise ValueError("SEARCH_MODEL_EXPORT_MISMATCH")

    return folder, differences


def build_zip(onnx_folder: Path, tokenizer_bytes: bytes) -> Path:
    """
    ML Commons 등록용 zip을 압축 없이, 파일 시각을 고정해 만든다.

    :param onnx_folder: model.onnx와 model.onnx_data가 있는 폴더.
    :param tokenizer_bytes: 입력 상한을 넣은 tokenizer.json 내용.
    :return: zip 경로.
    """

    target = ROOT / MODEL_KEY / f"{MODEL_KEY}-onnx.zip"
    temporary = target.with_suffix(".zip.partial")

    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_STORED) as bundle:
        for name in ("model.onnx", "model.onnx_data"):
            info = zipfile.ZipInfo(name, date_time=ZIP_TIMESTAMP)
            # model.onnx_data는 2GB를 넘으므로 처음부터 ZIP64 항목으로 쓴다.
            with (
                (onnx_folder / name).open("rb") as stream,
                bundle.open(info, "w", force_zip64=True) as out,
            ):
                while block := stream.read(16 * 1024 * 1024):
                    out.write(block)

        bundle.writestr(zipfile.ZipInfo("tokenizer.json", date_time=ZIP_TIMESTAMP), tokenizer_bytes)

    temporary.replace(target)

    return target


def reference_embeddings(onnx_folder: Path, tokenizer_bytes: bytes) -> list[list[float]]:
    """
    zip과 같은 ONNX·토크나이저로 기준 문장의 CLS 임베딩(L2 정규화)을 문장마다 따로 계산한다.

    :param onnx_folder: model.onnx가 있는 폴더.
    :param tokenizer_bytes: 입력 상한을 넣은 tokenizer.json 내용.
    :return: 기준 문장 순서대로의 1024차원 임베딩.
    :raises ValueError: 출력 차원이 1024가 아닌 경우.
    """

    tokenizer = Tokenizer.from_str(tokenizer_bytes.decode())
    session = onnxruntime.InferenceSession(
        str(onnx_folder / "model.onnx"), providers=["CPUExecutionProvider"]
    )
    vectors: list[list[float]] = []

    for text in (*REFERENCE_TEXTS, LONG_REFERENCE_TEXT):
        encoding = tokenizer.encode(text)
        ids = np.array([encoding.ids], dtype=np.int64)
        mask = np.array([encoding.attention_mask], dtype=np.int64)
        hidden = session.run(None, {"input_ids": ids, "attention_mask": mask})[0]
        cls = hidden[0, 0, :]
        if cls.shape[0] != EMBEDDING_DIMENSION:
            raise ValueError("SEARCH_MODEL_DIMENSION_MISMATCH")

        vectors.append([round(float(value), 7) for value in cls / np.linalg.norm(cls)])

    return vectors


def prepare_libtorch(platform: str) -> dict[str, str]:
    """
    DJL 캐시 구조로 libtorch와 DJL JNI 라이브러리를 받아 고정 SHA256을 확인한다.

    :param platform: linux-aarch64 또는 linux-x86_64.
    :return: DJL 캐시 루트 기준 경로별 SHA256.
    :raises ValueError: 파일 목록이나 SHA256이 고정값과 다른 경우.
    """

    flavor = DJL_FLAVORS[platform]
    root = ROOT / "djl/pytorch"
    library_dir = root / f"{PYTORCH_VERSION}-{flavor}-{platform}"
    library_dir.mkdir(parents=True, exist_ok=True)
    index_file = root / f"{PYTORCH_VERSION}.txt"
    expected_files = DJL_FILES[platform]

    with httpx.Client(timeout=httpx.Timeout(600, connect=30), follow_redirects=True) as client:
        if not index_file.exists():
            index_file.write_bytes(
                client.get(f"{DJL_BASE_URL}/files.txt").raise_for_status().content
            )

        require_sha256(index_file, DJL_INDEX_SHA256, "DJL_INDEX_CHANGED")

        prefix = f"{flavor}/{platform}/"
        entries = [line for line in index_file.read_text().splitlines() if line.startswith(prefix)]
        for entry in entries:
            name = unquote(Path(entry).name).removesuffix(".gz")
            target = library_dir / name
            if not target.exists():
                content = client.get(f"{DJL_BASE_URL}/{entry}").raise_for_status().content
                target.write_bytes(gzip.decompress(content))

        jni = library_dir / f"{DJL_VERSION}-libdjl_torch.so"
        if not jni.exists():
            jni_path = f"jnilib/{DJL_VERSION}/{platform}/{flavor}/libdjl_torch.so"
            jni.write_bytes(client.get(f"{DJL_BASE_URL}/{jni_path}").raise_for_status().content)

    present = {path.name for path in library_dir.iterdir() if path.is_file()}
    if present != set(expected_files):
        raise ValueError("DJL_FILE_SET_CHANGED")

    hashes = {f"pytorch/{PYTORCH_VERSION}.txt": DJL_INDEX_SHA256}
    for name, expected in expected_files.items():
        require_sha256(library_dir / name, expected, "DJL_CHECKSUM_MISMATCH")
        hashes[f"pytorch/{library_dir.name}/{name}"] = expected

    return hashes


def main() -> None:
    """
    모델 파일·등록 zip·libtorch·기준 임베딩을 준비하고 manifest.json을 쓴다.

    :return: 없음.
    """

    parser = argparse.ArgumentParser()
    parser.add_argument("platform", choices=sorted(DJL_FLAVORS))
    arguments = parser.parse_args()

    source = prepare_model_files()
    tokenizer_bytes = registration_tokenizer(source)
    onnx_folder, export_differences = prepare_onnx(source, tokenizer_bytes)
    archive = build_zip(onnx_folder, tokenizer_bytes)
    manifest = {
        "model": {
            "key": MODEL_KEY,
            "repository": MODEL_REPOSITORY,
            "revision": MODEL_REVISION,
            "files": MODEL_FILES,
            "onnx": {
                "opset": EXPORT_OPSET,
                "torch_version": torch.__version__,
                "pytorch_difference": export_differences,
                "files": {
                    name: sha256(onnx_folder / name) for name in ("model.onnx", "model.onnx_data")
                },
            },
            "zip": archive.name,
            "zip_sha256": sha256(archive),
            "zip_size_bytes": archive.stat().st_size,
            "input_tokens": MODEL_INPUT_TOKENS,
            "dimension": EMBEDDING_DIMENSION,
            "reference_texts": [*REFERENCE_TEXTS, LONG_REFERENCE_TEXT],
            "reference_embeddings": reference_embeddings(onnx_folder, tokenizer_bytes),
        },
        "measure_tokenizer": {
            "repository": MEASURE_TOKENIZER_REPOSITORY,
            "revision": MEASURE_TOKENIZER_REVISION,
            "sha256": MEASURE_TOKENIZER_SHA256,
        },
        "djl": {
            "platform": arguments.platform,
            "pytorch_version": PYTORCH_VERSION,
            "djl_version": DJL_VERSION,
            "files": prepare_libtorch(arguments.platform),
        },
    }
    (ROOT / "manifest.json").write_text(json.dumps(manifest, indent=1))
    print(json.dumps({"status": "prepared", "zip_sha256": manifest["model"]["zip_sha256"]}))


if __name__ == "__main__":
    main()
