# Third-Party Notices

Folqena is licensed under the [Apache License 2.0](LICENSE). It depends on, downloads, or runs the third-party software, models, fonts, and container images listed below. Each component remains under its own license. This file is a summary for convenience; the license text shipped with each component is authoritative.

Components fall into three groups:

- **Bundled**: copied into the Folqena container images built from this repository (Python packages, web UI packages, fonts, system packages).
- **Provisioned on demand**: model files that the explicit preparation scripts download from their original publishers after you run them. They are not stored in this repository.
- **Separate containers**: official upstream images that Folqena runs unmodified as separate processes (some with an added start or provisioning script).

## Models (provisioned on demand)

| Model | Publisher / source | Revision | License | Used for |
| --- | --- | --- | --- | --- |
| PP-OCRv5 detection (`ch_PP-OCRv5_det_mobile`, ONNX) | PaddleOCR, converted by RapidOCR | RapidOCR `v3.10.0` | Apache-2.0 | OCR text detection |
| PP-OCRv5 Korean recognition (`korean_PP-OCRv5_rec_mobile`, ONNX) | PaddleOCR, converted by RapidOCR | RapidOCR `v3.10.0` | Apache-2.0 | OCR text recognition |
| `docling-project/docling-layout-heron` | Docling project (IBM Research) | `8f39ad3c0b4c58e9c2d2c84a38465abf757272d8` | Apache-2.0 | Page layout analysis |
| `docling-project/docling-models` (TableFormer) | Docling project (IBM Research) | `fc0f2d45e2218ea24bce5045f58a389aed16dc23` | CDLA-Permissive-2.0 and Apache-2.0 | Table structure recognition |
| Tesseract `kor` / `eng` traineddata | Tesseract OCR (Debian `tesseract-ocr-kor`/`-eng` 1:4.1.0-2) | — | Apache-2.0 | Word-spacing helper in the structure worker |
| `nlpai-lab/KURE-v1` (exported to ONNX) | NLP&AI Lab, Korea University | `444abe2a0ef1d6fd226b31de0b94133430b4de8e` | MIT | Text embeddings |
| `BAAI/bge-m3` tokenizer | Beijing Academy of Artificial Intelligence | pinned in `docker/prepare-search-models.py` | MIT | Token counting for chunking |
| PyTorch native libraries for DJL | Deep Java Library (`publish.djl.ai`) | pinned in `docker/prepare-search-models.py` | BSD-3-Clause (PyTorch), Apache-2.0 (DJL) | Embedding inference inside OpenSearch ML Commons |

Optional answer models are not bundled or downloaded by Folqena. If you pull one into Ollama (for example `qwen3:8b`, `qwen3:14b` — Apache-2.0, `gpt-oss:20b` — Apache-2.0) or connect a hosted API (OpenAI, Anthropic, or any OpenAI-compatible server), its license or terms of service apply to your use.

## Separate containers

| Image | Version | License | Notes |
| --- | --- | --- | --- |
| PostgreSQL (`postgres`) | 17.12-bookworm | PostgreSQL License | Unmodified official image |
| OpenSearch (`opensearchproject/opensearch`) + `analysis-nori` plugin | 3.9.0 | Apache-2.0 | Plugin installed at build time; configuration files added |
| Garage (`dxflrs/garage`) | v2.5.0 | AGPL-3.0 | Unmodified Garage binary run as a separate container; Folqena only adds a start/provisioning script and talks to it over the S3 API. Source: <https://git.deuxfleurs.fr/Deuxfleurs/garage> |
| LiteLLM Proxy (`ghcr.io/berriai/litellm-non_root`) | 1.109.1 (pinned digest) | MIT (the image's `enterprise/` directory is under a separate BerriAI license and is not used) | Model gateway; Folqena adds a start/provisioning script |
| nginx (`nginx:1.30.8-alpine`) | 1.30.8 | BSD-2-Clause | Unmodified official image with mounted configuration |
| Ollama (`ollama/ollama`), optional | 0.40.16 | MIT | Only with the `models` profile |

## Web UI packages (bundled into the built UI)

| Package | Version | License |
| --- | --- | --- |
| react, react-dom, scheduler | 19.3.1, 19.3.1, 0.28.0 | MIT |
| react-router, @remix-run/route-pattern, cookie-es | 8.5.2, 0.22.1, 3.1.1 | MIT |
| @phosphor-icons/react (Phosphor Icons) | 2.1.10 | MIT |
| Pretendard (font) | 1.3.9 | SIL Open Font License 1.1 — full text in [licenses/Pretendard-OFL-1.1.txt](licenses/Pretendard-OFL-1.1.txt) |

Build-only tools (Vite, TypeScript, Tailwind CSS, and their dependencies; MIT, MPL-2.0, Apache-2.0, ISC, BSD, 0BSD, BlueOak-1.0.0) run in the image build and are not shipped. The full list is in `frontend/package-lock.json`.

## Go modules (bundled into the Go server binary)

The license and notice files of these modules and of the Go standard library (BSD-3-Clause) are copied into the Go server image under `/app/licenses/go`. The image is based on `gcr.io/distroless/static-debian12` (Debian packages `base-files`, `ca-certificates`, `netbase`, `tzdata`).

`go-pdfium` embeds a WebAssembly build of PDFium (BSD-3-Clause AND Apache-2.0) and its bundled libraries. Their license texts are copied into the Go server image under `/app/licenses/pdfium`.

| Module | Version | License |
| --- | --- | --- |
| github.com/aws/aws-sdk-go-v2 | v1.51.0 | Apache-2.0 |
| github.com/aws/smithy-go | v1.31.1 | Apache-2.0 |
| github.com/gabriel-vasile/mimetype | v1.4.16 | MIT |
| github.com/gin-contrib/sse | v1.2.1 | MIT |
| github.com/gin-gonic/gin | v1.12.0 | MIT |
| github.com/go-playground/locales | v0.14.2 | MIT |
| github.com/go-playground/universal-translator | v0.18.2 | MIT |
| github.com/go-playground/validator/v10 | v10.30.6 | MIT |
| github.com/goccy/go-yaml | v1.19.2 | MIT |
| github.com/google/uuid | v1.6.0 | BSD-3-Clause |
| github.com/jackc/pgpassfile | v1.0.0 | MIT |
| github.com/jackc/pgservicefile | v0.0.0-20240606120523-5a60cdf6a761 | MIT |
| github.com/jackc/pgx/v5 | v5.13.0 | MIT |
| github.com/jackc/puddle/v2 | v2.2.4 | MIT |
| github.com/jolestar/go-commons-pool/v2 | v2.1.2 | Apache-2.0 |
| github.com/klippa-app/go-pdfium | v1.21.5 | MIT |
| github.com/leodido/go-urn | v1.5.0 | MIT |
| github.com/mattn/go-isatty | v0.0.24 | MIT |
| github.com/mfridman/interpolate | v0.2.0 | MIT |
| github.com/pelletier/go-toml/v2 | v2.4.3 | MIT |
| github.com/pressly/goose/v3 | v3.30.2 | MIT |
| github.com/quic-go/qpack | v0.6.0 | MIT |
| github.com/quic-go/quic-go | v0.66.0 | MIT |
| github.com/tetratelabs/wazero | v1.12.0 | Apache-2.0 |
| github.com/ugorji/go/codec | v1.3.2 | MIT |
| go.mongodb.org/mongo-driver/v2 | v2.11.0 | Apache-2.0 |
| go.uber.org/multierr | v1.11.0 | MIT |
| golang.org/x/crypto | v0.62.0 | BSD-3-Clause |
| golang.org/x/image | v0.49.0 | BSD-3-Clause |
| golang.org/x/net | v0.65.0 | BSD-3-Clause |
| golang.org/x/sync | v0.25.0 | BSD-3-Clause |
| golang.org/x/sys | v0.51.0 | BSD-3-Clause |
| golang.org/x/term | v0.49.0 | BSD-3-Clause |
| golang.org/x/text | v0.45.0 | BSD-3-Clause |
| google.golang.org/protobuf | v1.36.12 | BSD-3-Clause |

## System packages in the images

| Package | Version | License | Image |
| --- | --- | --- | --- |
| Python (`python:3.13.18-slim-bookworm` base) | 3.13.18 | PSF-2.0; Debian packages under their own licenses (see `/usr/share/doc/*/copyright`) | all |
| fonts-nanum (Naver Nanum fonts) | 20200506-1 | SIL Open Font License 1.1 | Go server, OCR worker, checks |
| LibreOffice (`libreoffice-writer-nogui`, `-calc-nogui`, `-impress-nogui`) and its libraries | Debian bookworm 7.4.7 | MPL-2.0, others per Debian copyright | Python images; runs as a separate process to convert DOC, PPT, and XLS |
| tesseract-ocr and its shared libraries (Leptonica and others) | 5.3.0-2 | Apache-2.0 (Tesseract), BSD-2-Clause-like (Leptonica), others per Debian copyright | structure worker |
| libgomp1, libgl1, libglib2.0-0 | Debian bookworm | GPL-3.0 with GCC Runtime Library Exception, MIT, LGPL-2.1 | OCR worker |

## Python packages (bundled)

Resolved from `uv.lock` for the runtime extras (`structure`, `ocr`, `ocr-cuda`); development-only tools (pytest, mypy, Ruff, Playwright, and others) are excluded. The CUDA OCR image is optional and built only for NVIDIA deployments; the NVIDIA libraries it contains are distributed under the NVIDIA Software License Agreement.

| Package | Version | License | Used in |
| --- | --- | --- | --- |
| accelerate | 1.16.0 | Apache-2.0 | default images |
| annotated-doc | 0.0.6 | MIT | default images |
| annotated-types | 0.8.0 | MIT | default images |
| anyio | 4.16.0 | MIT | default images |
| asyncpg | 0.32.0 | Apache-2.0 | default images |
| attrs | 26.1.0 | MIT | default images |
| beautifulsoup4 | 4.14.3 | MIT | default images |
| botocore | 1.44.5 | Apache-2.0 | default images |
| certifi | 2026.10.23 | MPL-2.0 | default images |
| charset-normalizer | 3.5.2 | MIT | default images |
| click | 8.5.1 | BSD-3-Clause | default images |
| colorama | 0.4.6 | BSD-3-Clause | default images |
| colorlog | 6.12.0 | MIT | default images |
| defusedxml | 0.7.1 | PSF-2.0 | default images |
| dill | 0.4.1 | BSD-3-Clause | default images |
| doclang | 0.9.0 | Apache-2.0 | default images |
| docling-core | 2.107.1 | MIT | default images |
| docling-ibm-models | 4.0.4 | MIT | default images |
| docling-parse | 7.26.0 | MIT | default images |
| docling-slim | 2.150.1 | MIT | default images |
| et-xmlfile | 2.0.0 | MIT | default images |
| faker | 40.54.0 | MIT | default images |
| filelock | 4.2.12 | MIT | default images |
| filetype | 1.2.0 | MIT | default images |
| flatbuffers | 25.12.19 | Apache-2.0 | default images |
| fsspec | 2026.9.0 | BSD-3-Clause | default images |
| greenlet | 3.5.6 | MIT AND PSF-2.0 | default images |
| h11 | 0.16.0 | MIT | default images |
| hf-xet | 1.8.0 | Apache-2.0 | default images |
| httpcore | 1.0.9 | BSD-3-Clause | default images |
| httpx | 0.28.1 | BSD-3-Clause | default images |
| huggingface-hub | 1.33.0 | Apache-2.0 | default images |
| idna | 3.20 | BSD-3-Clause | default images |
| jinja2 | 3.1.6 | BSD-3-Clause | default images |
| jmespath | 1.1.0 | MIT | default images |
| jsonref | 1.1.0 | MIT | default images |
| jsonschema | 4.26.0 | MIT | default images |
| jsonschema-specifications | 2025.9.1 | MIT | default images |
| langcodes | 3.5.1 | MIT | default images |
| latex2mathml | 3.81.1 | MIT | default images |
| lxml | 6.1.3 | BSD-3-Clause | default images |
| mail-parser | 4.11.0 | Apache-2.0 | default images |
| markdown-it-py | 4.3.0 | MIT | default images |
| marko | 2.2.5 | MIT | default images |
| markupsafe | 3.0.4 | BSD-3-Clause | default images |
| mdurl | 0.1.2 | MIT | default images |
| mpire | 2.10.2 | MIT | default images |
| mpmath | 1.3.0 | BSD-3-Clause | default images |
| multiprocess | 0.70.19 | BSD-3-Clause | default images |
| networkx | 3.7 | BSD-3-Clause | default images |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | default images |
| nvidia-cublas | 13.10.1.6 | NVIDIA Software License (proprietary) | CUDA OCR image only |
| nvidia-cuda-nvrtc | 13.5.37 | NVIDIA Software License (proprietary) | CUDA OCR image only |
| nvidia-cuda-runtime | 13.5.37 | NVIDIA Software License (proprietary) | CUDA OCR image only |
| nvidia-cudnn-cu13 | 9.28.1.4 | NVIDIA Software License (proprietary) | CUDA OCR image only |
| nvidia-cufft | 12.5.0.14 | NVIDIA Software License (proprietary) | CUDA OCR image only |
| nvidia-curand | 10.4.5.25 | NVIDIA Software License (proprietary) | CUDA OCR image only |
| nvidia-nvjitlink | 13.5.37 | NVIDIA Software License (proprietary) | CUDA OCR image only |
| olefile | 0.47 | BSD-2-Clause | default images |
| omegaconf | 2.4.0 | BSD-3-Clause | default images |
| onnxruntime | 1.32.0 | MIT | default images |
| onnxruntime-gpu | 1.32.0 | MIT | CUDA OCR image only |
| opencv-python-headless | 5.1.0.95 | Apache-2.0 | default images |
| openpyxl | 3.1.5 | MIT | default images |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause | default images |
| pandas | 3.1.1 | BSD-3-Clause | default images |
| pillow | 13.0.0 | MIT-CMU | default images |
| pluggy | 1.7.0 | MIT | default images |
| polyfactory | 3.5.0 | MIT | default images |
| protobuf | 7.36.2 | BSD-3-Clause | default images |
| psutil | 7.2.2 | BSD-3-Clause | default images |
| pyclipper | 1.4.0 | MIT | default images |
| pydantic | 2.14.3 | MIT | default images |
| pydantic-core | 2.50.4 | MIT | default images |
| pydantic-settings | 2.16.3 | MIT | default images |
| pygments | 2.21.0 | BSD-2-Clause | default images |
| pylatexenc | 2.11 | MIT | default images |
| pypdfium2 | 5.15.2 | BSD-3-Clause AND Apache-2.0 (PDFium and bundled dependencies) | default images |
| python-dateutil | 2.9.0.post0 | Apache-2.0 AND BSD-3-Clause | default images |
| python-docx | 1.2.0 | MIT | default images |
| python-dotenv | 1.2.4 | BSD-3-Clause | default images |
| python-oxmsg | 0.0.2 | MIT | default images |
| python-pptx | 1.0.2 | MIT | default images |
| pyyaml | 6.0.3 | MIT | default images |
| rapidocr | 3.10.0 | Apache-2.0 | default images |
| referencing | 0.37.0 | MIT | default images |
| regex | 2026.11.18 | Apache-2.0 AND CNRI-Python | default images |
| requests | 2.34.2 | Apache-2.0 | default images |
| rich | 15.0.0 | MIT | default images |
| rpds-py | 2026.9.1 | MIT | default images |
| rtree | 1.4.1 | MIT | default images |
| safetensors | 0.8.0 | Apache-2.0 | default images |
| scipy | 1.18.1 | BSD-3-Clause | default images |
| semchunk | 3.2.5 | MIT | default images |
| setuptools | 84.2.1 | MIT | default images |
| shapely | 2.2.0 | BSD-3-Clause | default images |
| shellingham | 1.5.4 | ISC | default images |
| six | 1.17.0 | MIT | default images |
| soupsieve | 4.1.1 | MIT | default images |
| sqlalchemy | 2.1.9 | MIT | default images |
| sympy | 1.14.0 | BSD-3-Clause | default images |
| tabulate | 0.10.0 | MIT | default images |
| tokenizers | 0.23.3 | Apache-2.0 | default images |
| torch | 2.14.1, 2.14.1+cpu | BSD-3-Clause | default images |
| torchvision | 0.29.1, 0.29.1+cpu | BSD-3-Clause | default images |
| tqdm | 4.70.1 | MPL-2.0 AND MIT | default images |
| transformers | 5.23.0 | Apache-2.0 | default images |
| tree-sitter | 0.26.1 | MIT | default images |
| tree-sitter-c | 0.24.2 | MIT | default images |
| tree-sitter-javascript | 0.25.0 | MIT | default images |
| tree-sitter-python | 0.25.0 | MIT | default images |
| tree-sitter-typescript | 0.23.2 | MIT | default images |
| typer | 0.27.3 | MIT | default images |
| typing-extensions | 4.16.0 | PSF-2.0 | default images |
| typing-inspection | 0.4.5 | MIT | default images |
| tzdata | 2026.6 | Apache-2.0 | default images |
| urllib3 | 2.8.0 | MIT | default images |
| websockets | 17.4 | BSD-3-Clause | default images |
| xlsxwriter | 3.3.1 | BSD-2-Clause | default images |
