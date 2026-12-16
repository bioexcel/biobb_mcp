# biobb_mcp

An [MCP](https://modelcontextprotocol.io/) server for the [BioExcel Building Blocks (BioBB)](https://mmb.irbbarcelona.org/biobb/).
Ask an AI assistant for a workflow in plain words and get a project that runs:

> *"I have the lysozyme crystal structure and I want to simulate it. Can you get it ready? In water, neutral and relaxed. In Jupyter notebook."*

→ `lysozyme_md_setup.ipynb`, `environment.yml` (exact BioBB versions from Bioconda) and `README.md` (how to install and run it),
plus `biobb_spec.json`: the recipe the files were generated from. Give it back to the assistant later to modify the
workflow; the generated README explains it, with a step of that project as an example.

Two outputs ("flavours") are supported: a **Jupyter notebook** in the style of the BioBB tutorials, or **pure Python**
(`workflow.py` + `workflow.yml`, the layout of [biobb_workflows](https://github.com/bioexcel/biobb_workflows)).

The assistant can:
- take a curated BioBB workflow as it is, with new inputs;
- modify one: change parameters, add, remove or replace steps, run steps for every item of a list;
- compose a **completely new workflow** from any of the ~250 building blocks.

Whatever the route, the server checks the result against the BioBB metadata before writing any file.

## Connect

The hosted server at MMB/IRB is free and needs no sign-in. Its URL:

```
https://mmb.irbbarcelona.org/biobb-mcp/mcp
```

The [landing page](https://mmb.irbbarcelona.org/biobb-mcp/) repeats these instructions.

Each client keeps its own list of MCP servers: a server added to Claude Code does not appear among the
claude.ai or Claude Desktop connectors, and the other way round.

**Claude Code**

```console
claude mcp add --scope user --transport http biobb https://mmb.irbbarcelona.org/biobb-mcp/mcp
```

`--scope user` makes it available in all your projects; start a new session afterwards.

**claude.ai and Claude Desktop (custom connector)**

Claude's servers connect to the URL, so it must be public HTTPS. The hosted URL works; a server on `localhost` can't be added here.

- **Pro or Max:** *Settings → Connectors → Add custom connector*, paste the URL.
- **Team or Enterprise:** members can't add custom connectors, so the button is disabled for them.
  1. An organization owner adds it once: *Organization settings → Connectors → Add → Custom → Web*, paste the URL, no authentication.
  2. Each member then connects it from their own *Settings → Connectors*.

  See [Get started with custom connectors using remote MCP](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp).

**VS Code (Copilot agent mode)**

Open the Command Palette, run **MCP: Add Server**, choose **HTTP**, paste the URL and choose where to save it.
To write the configuration by hand, create `.vscode/mcp.json` in your project folder (it does not exist until you
create it):

```json
{"servers": {"biobb": {"type": "http", "url": "https://mmb.irbbarcelona.org/biobb-mcp/mcp"}}}
```

Newer VS Code versions can also save to `.mcp.json` at the workspace root, which uses `mcpServers` instead of
`servers`. See [Add and use MCP servers in VS Code](https://code.visualstudio.com/docs/agent-customization/mcp-servers).

**ChatGPT**

In developer mode, add a connector with the URL. Like claude.ai, it needs a public HTTPS URL.

### Run it locally

You don't need this to use the hosted server. It's for development, offline work, or keeping everything on your own machine.

```console
pip install biobb_mcp
claude mcp add --scope user biobb -- biobb-mcp      # Claude Code, launched on demand (stdio)
```

Or run the server image, and connect Claude Code or VS Code to `http://localhost:8000/mcp`:

```console
docker run -d --name biobb-mcp-local --restart unless-stopped -p 127.0.0.1:8000:8000 \
  ghcr.io/bioexcel/biobb_mcp:staging --serve-downloads --download-url http://localhost:8000/downloads
```

- **Apple silicon:** add `--platform linux/amd64`, because the image is built for amd64.
- **Without Docker:** `biobb-mcp --transport streamable-http --port 8000 --serve-downloads` does the same.
- **Writing files directly:** with `biobb-mcp --allow-local-write`, `generate_project` can also write the files straight into a folder (`output_dir`).

## What the assistant gets

| Tool | Use |
|---|---|
| `list_packages` | the active BioBB packages and versions |
| `search_blocks(query, consumes, produces, package)` | find blocks by words or file formats ("what can take my .xtc?") |
| `get_block(name)` | file arguments, formats, properties, allowed values, import line, examples, and which blocks usually come before and after it |
| `search_workflows(query)` | curated workflows that fit the request (close / partial / weak) |
| `get_workflow(name, flavour)` | a curated workflow as an editable spec |
| `validate_workflow(spec)` | errors with hints (unknown block or property, wrong format, broken wiring, undefined variable…) |
| `generate_project(spec, flavour)` | the files, as download links (and a zip) |

Resources: `biobb://protocol-hints` (what "neutral", "relaxed", "in water"… mean in BioBB terms), `biobb://spec-schema`,
`biobb://blocks/{name}`, `biobb://workflows/{name}/{file}`, `biobb://bundles/{id}/{file}`. Prompt: `build_workflow`.

The server never calls an LLM and never runs the generated code. Users don't upload structures: a project
references the user's files by name, or fetches PDB codes when it runs.

## How it works

```
bioexcel/biobb (registry: which packages are active) ────┐
biobb_* package repos, at their latest Bioconda release ─┼─► catalog (biobb_mcp/data) ─► MCP tools
bioexcel/biobb_workflows + tutorial notebooks ───────────┘       │
                                                                 ▼
          LLM builds a WorkflowSpec ─► validator ─► renderers ─► notebook | workflow.py/yml + environment.yml + README.md
```

- **Catalog** (`biobb_mcp/catalog/`):
  - The block metadata comes from each package's `json_schemas/`, plus docstring and test-config examples.
  - The curated workflows are parsed into editable templates:
    - from `workflow.yml` and `workflow.py`, where loops and `if` flags become spec constructs;
    - from the tutorial notebooks, where each block cell becomes a step and keeps its tutorial text, and every other cell becomes a curated code step.
  - Rendering any of the 36 templates calls the same blocks, in the same order, as the original (this is tested).
- **WorkflowSpec** (`biobb_mcp/spec.py`): ordered `block`, `code` and `foreach` steps. File arguments are wired with the biobb_workflows syntax (`file:`, `dependency/<step>/<output>`).
- **Validator** (`biobb_mcp/validate.py`): per flavour. It checks blocks, file arguments and formats, wiring, properties, loops, code steps and name clashes. Values from a spec only reach generated code as Python literals.
- **Renderers** (`biobb_mcp/render/`): the notebook in BioBB tutorial style (Mol\* viewers and plotly plots), the python flavour, `environment.yml` and `README.md`.

## Development

```console
conda create -p ./.condaenv python=3.12 && ./.condaenv/bin/pip install -e ".[dev]"
pytest                                   # unit tests
biobb-mcp-build-catalog                  # rebuild biobb_mcp/data (set GITHUB_TOKEN for the API rate limit)
python scripts/catalog_update.py --dry-run   # what changed since the committed snapshot
python tests/e2e/make_env.py && conda env create -p tests/e2e/work/env -f tests/e2e/work/environment.yml
python tests/e2e/run_e2e.py --env tests/e2e/work/env   # scenarios A-C, both flavours, real GROMACS runs
```

The end-to-end scenarios (`tests/scenarios.py`):

- **A:** lysozyme in water, neutral and relaxed (adapted from `biobb_wf_md_setup`).
- **B:** two proteins prepared in a loop, plus a custom plot comparing them.
- **C:** a new trajectory-analysis workflow (centre, RMSD, RMSF, radius of gyration, clustering) on A's trajectory.

## Updates and deployment

- **Catalog updates:** `catalog-update.yml` rebuilds the catalog daily (or on a `biobb-release` dispatch).
  - It only uses versions that are on Bioconda (`main` label), and classifies the changes.
  - Additive changes (new versions, blocks, packages or workflows) merge themselves once CI and the end-to-end tests pass.
  - Breaking changes wait for a maintainer.
- **Releases:** `release.yml` is tag-driven; the version lives only in the tag.
  - Tags are cut automatically when the bot's catalog update merges into `main`, or by hand (*Actions → Release → Run workflow*). Ordinary pushes to `main` never release.
  - A tag publishes to PyPI and builds `ghcr.io/bioexcel/biobb_mcp`, moves the `staging` tag, smoke-tests staging (`scripts/smoke_test.py`), then moves `production`.
  - Nothing runs until the repository variable `RELEASES_ENABLED` is `true`.
- **Hosting:** production and staging run at MMB as Docker Swarm services behind Traefik.
  - A cron job on the host follows the moved tags every 5 minutes; GitHub never connects to the host.
  - [deploy/](deploy/) shows the same setup for a standalone host, with Compose, nginx and a systemd timer.
  - Each server serves its own downloads and deletes generated projects after 30 days.

Server environment variables: `BIOBB_MCP_PUBLIC_URL`, `BIOBB_MCP_DOWNLOAD_URL`, `BIOBB_MCP_BUNDLES_DIR`,
`BIOBB_MCP_BUNDLE_TTL_DAYS`, `BIOBB_MCP_DATA`.

## Copyright & Licensing

This software has been developed in the [MMB group](http://mmb.irbbarcelona.org) at the [BSC](http://www.bsc.es/) & [IRB](https://www.irbbarcelona.org/) for the [European BioExcel](http://bioexcel.eu/), funded by the European Commission (EU Horizon Europe [101093290](https://cordis.europa.eu/project/id/101093290), EU H2020 [823830](http://cordis.europa.eu/projects/823830), EU H2020 [675728](http://cordis.europa.eu/projects/675728)).

* (c) 2015-2026 [Barcelona Supercomputing Center](https://www.bsc.es/)
* (c) 2015-2026 [Institute for Research in Biomedicine](https://www.irbbarcelona.org/)

Licensed under the [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0), see the file LICENSE for details.
