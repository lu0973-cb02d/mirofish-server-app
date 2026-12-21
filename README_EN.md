# MiroFish Server + Android App

A personal derivative deployment of [MiroFish](https://github.com/666ghj/MiroFish). It runs the simulation engine on your own Linux server and provides an Android app for uploading material, building graphs, running simulations, reading reports, and interviewing simulated characters.

This is not an official MiroFish release.

## What it provides

- Server-side data storage and self-managed deployment
- Android workflow for ontology, graph, simulation, reports, chat, and interviews
- Ordered model fallback and per-work model routing
- Vertex Gemini key rotation and Zep account selection
- Resume support for interrupted graph builds
- Password login, lockout, encrypted key storage, and redacted logs

## Quick start

Read the [Chinese deployment guide](README.md) first. You need an Ubuntu server, a domain or reachable address, HTTPS, model providers, and Zep access. The Android app is under the mobile directory.

## Development

Backend tests:

~~~bash
uv sync --project backend --frozen
uv run --project backend --frozen python -m pytest -q
~~~

## Security

Never commit API keys, passwords, certificates, server addresses, uploaded material, or generated reports. See [CONTRIBUTING.md](CONTRIBUTING.md) before opening an issue.

## License

The repository is licensed under AGPL-3.0. Upstream attribution and source information are documented in the repository.
