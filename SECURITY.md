# Security Policy

## Reporting a vulnerability

Please do not open a public issue for security problems. Use GitHub's private vulnerability reporting instead: open the repository's **Security** tab and choose **Report a vulnerability**.

Include the affected version or commit, the component (API, worker, web UI, Docker configuration), steps to reproduce, and the impact you observed. Do not include real confidential documents; a synthetic file that reproduces the problem is enough.

We will acknowledge the report, investigate, and coordinate a fix and disclosure date with you.

## Scope

In scope: the code, Dockerfiles, Compose files, and preparation scripts in this repository.

Out of scope: vulnerabilities in third-party components (OpenSearch, PostgreSQL, Garage, LiteLLM, Ollama, nginx, Python packages, models) that are not caused by how Folqena configures or uses them. Please report those to the upstream project.

## Deployment notes

- Folqena is designed for a trusted internal network. Traffic inside the Docker network `folqena-net` is not encrypted, so restrict which hosts and containers can join it.
- Keep environment files (`.env`, `.env.dev`, `.env.local`) and certificate keys at mode `0600` and out of version control.
- To stop administrators from registering external model providers (OpenAI API, Claude API), run `FOLQENA_ALLOW_EXTERNAL_MODELS=false docker/setup LOCAL`.
