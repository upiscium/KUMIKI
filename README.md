[日本語](README.ja.md) | English

# KUMIKI

## What KUMIKI is

KUMIKI is the repository that holds KAGARI MVI (the worker that implements approved GitHub Issues) and the Source Guard (the source-collaboration checks). KAGARI is the framework and the worker's name; KUMIKI is the repository that hosts it, the way a joinery frame holds its parts.

## Ended support

Support for the following ended with ADR-0015. Past tags and Releases are kept.

- The five `Template-Agent-*` repositories (archived) and `nix flake init -t`.
- The old AgentCore: v3 and v4, vNext, Metadata v2, loopback, and the Nix outputs of the v0.1.0 GA.

For the old documents, see `docs/` at the tag `v0.3.0`: <https://github.com/upiscium/KUMIKI/tree/v0.3.0/docs>.

## Layout

- `components/kagari-mvi/`: KAGARI MVI (code, tests, NixOS module).
- `just/mvi.just`: `just` recipes for KAGARI MVI.
- `tools/source_*` and `just/source.just`: the Source Guard tools and recipes.
- `tools/ci_contract_runner.py`: the CI contract runner.
- `tests/`: tests for the Source Guard and the CI contract.
- `flake.nix` outputs: `source-collaboration`, `source-authority-locator`, `nixosModules.kagari-mvi`, and `devShells`.

## Develop KUMIKI

The repository root `flake.nix` is the development-environment source of truth. Its default devShell provides the repository tools required for KUMIKI development, including `just`, `python3`, `git`, and `gh`.

With `direnv` and `nix-direnv` installed on the host, approve the repository once:

```sh
direnv allow
```

After that, entering the checkout automatically loads the flake devShell through `.envrc`, so commands such as `just --list` are available without manually prefixing them with `nix develop`.

If direnv is not available, enter the same environment explicitly:

```sh
nix develop
```

Do not install or pin a separate repository-local `just` binary. Keep required development tools in the root flake so direnv and manual `nix develop` use the same environment.

## KAGARI MVI

See [components/kagari-mvi/README.md](components/kagari-mvi/README.md). NixOS hosts use the module `nixosModules.kagari-mvi`; other hosts use the imperative `install` (see that README).

## Source Guard

See [docs/source-collaboration.md](docs/source-collaboration.md) and [docs/source-authority-locator.md](docs/source-authority-locator.md).

The name `templates-source` is kept on purpose, by the decision in ADR-0015.

## Tests and CI

```sh
python3 components/kagari-mvi/test_kagari_mvi.py
python3 tools/ci_contract_runner.py verify
python3 tools/ci_contract_runner.py run --shard 0
nix flake check --all-systems --no-build
```

The workflow is `KUMIKI CI` (`.github/workflows/kumiki-ci.yml`). The required check is `contracts`.

## ADRs

Design decisions are recorded in [docs/adr/README.md](docs/adr/README.md).
