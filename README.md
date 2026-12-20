# Folqena

**A self-hosted knowledge base for Korean and English documents.**

Upload PDFs, scans, images, and Office files. Folqena extracts their text and tables with OCR and layout analysis, then indexes them so you can search by keyword and meaning together. Ask a question and it answers from the passages it found; click a citation to open the source document at that page. When it finds no supporting passage, it says the evidence is insufficient instead of guessing.

Document analysis and search run on the server you operate, with no external service, and the originals, extracted text, and search index are stored there too. For answers, choose a local model such as Ollama, or the OpenAI or Claude API. Upload, analysis, and search work even without an answer model.

[한국어](README.ko.md)

![Chat answer citing a text PDF and a scanned meeting note](docs/images/chat.png)

*The web UI is in Korean. The answer above cites a table in a text PDF and a scanned meeting note read by OCR (synthetic sample documents).*

## Features

- **Document analysis**: PDF (text, scanned, or mixed), PNG/JPEG, Word, PowerPoint, Excel, Hangul (HWP/HWPX), TXT, Markdown, CSV, HTML, and ZIP archives of these. OCR and layout analysis extract text and table structure, and passages keep their page, slide, or sheet location where the format has one.
- **Hybrid search**: keyword and semantic search combined, for Korean and English. Searches and chat questions can be limited to chosen files, tags, or upload dates.
- **Agents**: each project can define assistants with their own instructions, model, and document scope, and pick one in chat. Agents can only search and read documents.
- **Answers with citations**: answers cite only passages that were actually retrieved, and say the evidence is insufficient when no supporting passage is found. Without an answer model, chat shows the most relevant passages.
- **Document comparison**: shows which articles, sentences, and table rows changed between two versions of a document, with links to the source passages.
- **Your choice of model**: Ollama, an OpenAI-compatible server such as vLLM, the OpenAI API, or the Claude API.
- **Projects and roles**, project **API keys**, a read-only **MCP server**, and a **usage** view.

![Analysis view: source page with extracted lines on the left, extracted text on the right](docs/images/analysis.png)

*The analysis view shows where each extracted line, paragraph, and table cell came from on the original page.*

## Requirements

- Linux or macOS with Docker Engine and Compose v2. The installing user must be able to run `docker` without `sudo`.
- 4 CPU cores, 16 GB RAM, and 60 GB of disk. A GPU is not required.
- On Linux, `vm.max_map_count` must be at least 262144 (required by OpenSearch).

## Installation

Install a release. Replace `v0.7.0` with the latest version on the [Releases](https://github.com/jintaekimmm/folqena/releases) page; `main` may contain unreleased changes.

```sh
git clone --branch v0.7.0 https://github.com/jintaekimmm/folqena.git
cd folqena
docker/create-env LOCAL   # create .env.local with random secrets
docker/setup LOCAL
```

`docker/create-env` writes every setting to `.env.local`, with a comment explaining each one. The defaults work as they are; edit the port, certificate, or other values before running setup if you need to.

The first setup run builds the images and downloads the OCR, layout, and embedding models, which takes 20 to 45 minutes. Running it again keeps your data.

To upgrade or roll back to another release, see [docs/operations.md](docs/operations.md).

## First sign-in

When setup finishes, it prints the address and the first administrator account:

```text
Folqena is running at https://localhost/ (setup took 24m10s, log: .runtime/setup.log)
From other computers, open https://<this server's IP or domain>/.

First administrator
  login:    admin
  password: <random password>
```

The web UI is in Korean. Menu and button names below are given in Korean with a translation.

1. Open `https://localhost/`, or `https://<server IP or domain>/` from another computer. The certificate is self-signed at first, so the browser shows a warning; see [HTTPS certificate](#https-certificate) to remove it.
2. Sign in as `admin` with the printed password. The password is also saved in `.runtime/local/initial-admin-password` (readable only by its owner).
3. Change the password from the account icon at the bottom left (**내 계정**, My account), then delete that file.

To add people, create accounts under **시스템 관리 > 사용자** (System admin > Users), then add them to a project on its **구성원** (Members) page with a role (admin, member, or viewer).

## Connecting an answer model

Right after installation there is no answer model. Uploading, analysis, and search all work, but chat shows the relevant passages instead of a written answer. A system administrator registers a model once to enable answers.

1. Decide where the model runs. A CPU-only server is too slow, so use a machine with a GPU or an external provider.
   - **Ollama** (for example, on another computer with a GPU): pull a model (`ollama pull qwen3:8b`) and start Ollama with `OLLAMA_HOST=0.0.0.0` so the Folqena server can reach it. Even if Ollama runs on the same computer as Folqena, register it by that computer's IP address, not `localhost`.
   - **OpenAI-compatible servers** (vLLM and others), the **OpenAI API**, and the **Claude API** need only an address, an API key, and a model name.
2. Sign in as an administrator and open **시스템 관리 > 답변 모델** (System admin > Answer models).
3. In the **시스템 기본** (System default) card, click **모델 바꾸기** (Change model) and fill in:

   | Kind | Fields |
   | --- | --- |
   | Ollama | Host (for example `192.168.0.30`), port `11434`, model name (for example `qwen3:8b`) |
   | OpenAI-compatible server | Address (for example `https://llm.internal:8000/v1`), API key (optional), model name |
   | OpenAI API | API key, model name |
   | Claude API | API key, model name |

4. Click **연결 확인 후 적용** (Apply after connection check). The model is applied only if a short test call succeeds; otherwise the cause (address, model name, API key, and so on) is shown.
5. Ask a question in a project's **채팅** (Chat). Answers now cite their sources.

Every project uses the system default model. To let projects use different models, run Ollama on the same server, or block external providers, see [docs/answer-models.md](docs/answer-models.md).

## Getting started

1. Create a project with **새 프로젝트** (New project) at the top right of **모든 프로젝트** (All projects).
2. Upload documents on the project's **파일** (Files) page. When analysis finishes, the status changes to **완료** (Done), or **검토 필요** (Needs review) when something should be checked against the original.
3. Ask about the documents in **채팅** (Chat). Click a citation to open that page of the document.

Operational settings such as the upload size limit, analysis time limit, and login lockout are under **시스템 관리 > 시스템 설정** (System admin > System settings). **시스템 관리 > 시스템 상태** (System admin > System status) shows whether the document worker is responding, queued and failed jobs, and the search engine's disk usage.

## HTTPS certificate

By default, setup creates a self-signed certificate (`.runtime/local/tls.crt`). Browsers warn about it, so either add it to your computers' trusted certificates or use a certificate you already have.

If you connect through other addresses, add them to the certificate. You do not need to repeat this on later runs.

```sh
FOLQENA_HOSTS=192.168.0.20,kb.example.com docker/setup LOCAL
```

Certificates created by setup are valid for one year. Schedule `docker/renew-certificates LOCAL` with cron to renew them automatically ([details, in Korean](docs/operations.md#인증서-갱신)).

To use your own certificate:

1. Put the certificate (PEM including intermediate certificates) and private key on the server. The proxy container user (UID 101) must be able to read the key.

   ```sh
   sudo chown 101 /etc/folqena/tls/privkey.pem && sudo chmod 400 /etc/folqena/tls/privkey.pem
   ```

2. Set `TLS_CERT_FILE` and `TLS_KEY_FILE` in `.env.local` to those paths and run `docker/setup LOCAL`. Setup never creates or changes these files.
3. After renewing the certificate, recreate the proxy with `docker/compose LOCAL up -d --force-recreate proxy`.

## MCP

Create an API key on a project's settings page and add the server to your MCP client. For Claude Code:

```sh
claude mcp add --transport http folqena https://folqena.internal/mcp --header "Authorization: Bearer fq_..."
```

See [docs/mcp.md](docs/mcp.md).

## Documentation

Detailed documentation is written in Korean.

| Topic | Document |
| --- | --- |
| Installation, backup, upgrade, troubleshooting | [docs/operations.md](docs/operations.md) |
| Answer models | [docs/answer-models.md](docs/answer-models.md) |
| CPU and GPU performance | [docs/performance.md](docs/performance.md) |
| Document formats and processing, OCR | [docs/documents.md](docs/documents.md) |
| Search, answers, chat, related keywords | [docs/search.md](docs/search.md) |
| Accounts, roles, API keys | [docs/auth.md](docs/auth.md) |
| MCP server | [docs/mcp.md](docs/mcp.md) |
| Web UI | [docs/web.md](docs/web.md) |
| Usage records | [docs/usage.md](docs/usage.md) |
| Development and tests | [docs/development.md](docs/development.md) |

## Limitations

- OCR and table recognition can be wrong. Check important numbers against the original page.
- Password-protected files, Office files with macros, and distribution-only HWP files are not supported.

## Security

Please report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

## License

Folqena is licensed under the [Apache License 2.0](LICENSE). Third-party software, models, and fonts keep their own licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
