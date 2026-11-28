# mcpcensus

How much context do MCP servers cost an agent, and how well-formed are their tool definitions?

`mcpcensus` is two things:

1. **A linter for MCP tool definitions.** Point it at a `tools/list` JSON dump or at a server's source
   directory and it reports the token cost of every tool and concrete problems: missing or one-word
   descriptions, parameters without descriptions or types, names that the Anthropic and OpenAI APIs
   reject, destructive-looking tools without annotations, and descriptions that address the model.
2. **A census.** It finds MCP server repositories (official registry, GitHub topics, vendor list),
   extracts their tool definitions *statically* from source, and measures all of them the same way.

## Results (28 November 2026)

Full results, tables and limits: [results/RESULTS.md](results/RESULTS.md). The talk built on them:
[TALK.md](TALK.md).

- 1,802 MCP servers in 1,375 repositories (every eligible repository with at least 100 stars, plus vendor
  servers), 51,975 tools.
- The median server costs **1,952 tokens** of tool definitions per request; **13.0%** cost more than
  10,000 and 6.4% more than 20,000. Descriptions are only 35% of those tokens; schemas and names are the rest.
- **37.1%** of parameters have no description; 1.9% of tools have no description.
- 29.8% of tools declare any annotation hint; **66.5%** of tools named like delete, drop, write or exec
  declare none. mcp-go's defaults advertise 858 read-style tools as destructive.
- 633 tool names in 29 servers break the Anthropic/OpenAI function-name rule; `search` is a tool name in
  78 repositories.
- 1.7% of descriptions address the model; read by hand, none asks it to ignore instructions or hides what
  a tool does.
- Validation against 12 live first-party servers: 258/258 tools found, 91.8% of live tokens recovered.

## Install

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[test]'     # one runtime dependency: tiktoken
pytest
```

## Lint your server

```bash
# from a live dump (exact): save the result of tools/list as JSON
mcpcensus lint tools.json

# from source (static extraction, no code is run)
mcpcensus lint path/to/your-server

# machine-readable, fail CI on warnings too
mcpcensus lint tools.json --json --strict
```

Example (the reference `fetch` server's live dump, info level):

```
$ mcpcensus lint results/validation/dumps/fetch.json --min-severity info
1 tools, 296 tokens of tool definitions per request (o200k_base)
largest: fetch (296)
info    MC040 fetch: description addresses the model (about-the-model): 'originally you did'; check that this is intended and visible to users
info    MC040 fetch: description addresses the model (about-the-model): 'this tool now grants you'; check that this is intended and visible to users
```

| code | severity | check |
|---|---|---|
| MC001 | error | tool has no description |
| MC002 | warning | description is one word |
| MC003 | info | description is two words |
| MC004 | warning | description over 500 tokens |
| MC005 | warning | one tool definition over 1,000 tokens |
| MC010 | error | inputSchema missing or not `"type": "object"` |
| MC011 | warning | top-level parameter has no description |
| MC012 | warning | parameter has no type (`type`, `enum`, `const`, `anyOf`, `oneOf`, `allOf`, `$ref`) |
| MC013 | error | `required` names a property that does not exist |
| MC020 | error | name outside the MCP spec guidance `[A-Za-z0-9_.-]{1,128}` |
| MC021 | warning | name rejected as a function name by the Anthropic and OpenAI APIs (`^[a-zA-Z0-9_-]{1,64}$`) |
| MC022 | error | the same name defined twice in one server |
| MC030 | warning | name looks destructive (delete, remove, drop, write, exec, …) and no annotation hints are set |
| MC031 | warning | name looks destructive but `readOnlyHint: true` |
| MC032 | info | no annotation hints at all |
| MC040 | info | description addresses the model (call order, hide from user, skip confirmation, override, about the model) |
| MC050 | info/warning | server total over 5k / 10k / 20k tokens |

`MC040` is a prompt for a human to look, not a verdict: "call this before editing a file" is often good
guidance. The census results quote every example that is reported, checked by hand.

## How tokens are counted

Each tool is serialised as compact JSON of the three fields clients forward to the model,
`{"name", "description", "inputSchema"}`, and tokenised with OpenAI's `o200k_base` via `tiktoken`.
Annotations, `title` and `outputSchema` are not counted. A provider adds its own wrapping and uses its
own tokenizer, so treat the numbers as a consistent yardstick. As a calibration point, the same 41 tools
(filesystem + Playwright) measure 6,863 tokens here; Claude's own count of those two servers, measured
through a proxy in the earlier whittle benchmark, was
8,855 (about 1.29× more; the server versions differ slightly).

## How the census works

```bash
export GH_TOKEN=...               # read-only token; only public data is read
mcpcensus census run              # population -> fetch -> extract -> results/raw/*.jsonl
mcpcensus census analyze          # results/summary.json and results/tables/*.csv
mcpcensus validate --dump         # trusted servers only: Docker tools/list vs static extraction
```

1. **Population.** Every `latest` entry in the official registry
   (`https://registry.modelcontextprotocol.io/v0/servers?version=latest`), every repository with at least
   100 stars under the GitHub topics `mcp-server`, `mcp-servers`, `model-context-protocol`,
   `modelcontextprotocol` and `mcp` (the last three only if the name or description says "server"), and a
   hand-kept list of first-party vendor servers ([vendors.txt](src/mcpcensus/vendors.txt)). Repositories
   are de-duplicated by canonical name; forks, archived repositories, SDKs, frameworks and "awesome"
   lists are excluded, as are registry-only repositories with fewer than 10 stars. Of the rest, every
   repository with at least 100 stars, plus every vendor repository, is measured, in descending star order.
2. **Fetch.** The tarball of the default branch at a pinned commit is streamed; only source files and
   manifests (≤ 400 KB each) are written to disk. Test, example, docs, build and vendor directories are
   skipped. Repositories whose disk usage exceeds 20 MB are checked through the git tree API: if the
   snapshot is under 150 MB the tarball is used as usual, otherwise only source files under a path
   containing "mcp" (and the manifests above them) are downloaded (138 of 2,503 repositories).
   Responses are cached under `.cache/`.
3. **Extract, statically.** No third-party code is run. Each language has a small evaluator for literal
   values that never executes anything:
   - TypeScript/JavaScript: `server.tool(...)`, `server.registerTool(...)`, `addTool({...})`, tool objects
     with `name` + `inputSchema` (low-level `ListTools` handlers, `defineTool`, FastMCP-TS), class-based
     tools; zod chains are converted to JSON Schema the way the SDK does it (draft-07 for zod 3 with
     zod-to-json-schema, 2020-12 for zod 4, input-mode for SDK v2); constants, TS enums, template
     literals, `dedent`, spreads and single-`return` helper functions are resolved across files.
   - Python (`ast` only): `@mcp.tool` decorators (official SDK and `fastmcp`) with signatures, `Annotated`,
     `Field(...)`, docstrings and pydantic models; low-level `Tool(name=..., inputSchema=...)` including
     `Model.model_json_schema()`.
   - Go: mark3labs/mcp-go `mcp.NewTool(...)` options and the official go-sdk `mcp.Tool{...}` literals, with
     input schemas from `jsonschema.Schema` literals or inferred from the handler's argument struct.
   - Rust: rmcp `#[tool(...)]` methods with `Parameters<T>` structs (schemars-style).
   - A repository counts only if a manifest depends on an MCP SDK, and a tool counts only if its package
     contains MCP server code (`McpServer`, `FastMCP`/`MCPServer`, `NewMCPServer`, rmcp `ServerHandler`, …)
     or its file mentions MCP. This keeps out agents' internal tools and client code.
4. **Group.** A repository is one server, unless three or more runnable packages in it (npm `bin`, Python
   `[project.scripts]`, Go module, Cloudflare `wrangler` config) each define tools; then each is a server.
   Servers whose tool names and descriptions are identical to a more-starred server are dropped as copies.
5. **Validate.** For 12 servers from trusted publishers, the published package was run inside Docker
   (`--memory 2g --cpus 2 --cap-drop ALL --security-opt no-new-privileges`, no credentials, no host mounts,
   one at a time) and its exact `tools/list` was recorded over stdio. The same version's source was
   extracted statically and compared. See [results/RESULTS.md](results/RESULTS.md#validation).

## Limits

- **Static extraction undercounts what it cannot resolve.** Values built at runtime (schemas assembled
  imperatively, descriptions read from files or the network, OpenAPI-generated tools) are left out or
  partly empty. Every tool with an unresolved part is flagged; the results report the share and a
  robustness check on fully resolved servers. On the validation set, static extraction recovered 91.8%
  of the live tokens for the same tools.
- **Static extraction counts every tool in the source**, including tools behind feature flags,
  opt-in capabilities or toolsets that are off by default. For five of the twelve validated servers the
  default configuration exposes fewer tools than the source defines. Per-server numbers are therefore
  "with every option on"; the validation table gives default-configuration numbers where measured.
- **Remote-only servers are not measured.** Most registry entries are hosted endpoints with no public
  source; they would need credentials and live calls.
- **Languages:** Java, Kotlin, C#, Ruby, PHP and Swift servers are counted as not measured.
- **Popularity is GitHub stars**, a rough proxy for use and sometimes inflated (one repository created in
  April 2026 shows 481,502 stars). Download counts were not used.
- **Two outliers were corrected by hand** after reading their source (`HAND_CORRECTIONS` in
  `analyze.py`): a generated API catalog that is not exposed as MCP tools, and integration tools that load
  only when enabled.
- **Pattern-based checks are heuristics.** Destructive-name detection and instruction-phrase detection
  are word lists; reported examples were read by hand.
- The census is a snapshot of default branches on the date in RESULTS.md. To re-analyse it offline, run
  `mcpcensus census analyze` (it reads `results/raw/*.gz`); to resume or extend a run, gunzip
  `repos.jsonl`, `servers.jsonl`, `tools.jsonl` and `population.json` in `results/raw/` first.

## Safety

The census never runs code it downloads. Archives are streamed and only regular source files are
written, with sanitised paths. Python sources are parsed with `ast`, others with the tokenizer in
`cparse.py`. Only the twelve validation servers, all from first-party publishers, were executed, each in
a locked-down container that was removed afterwards. The GitHub token is read from the environment and
never written.

## Layout

```
src/mcpcensus/   cli, lint, tokens, extractors (cparse, jsextract, pyextract, goextract, rsextract),
                 extract (dispatch), github (cache), population, census, analyze, validate
validation/      servers.json: the 12 trusted servers, pinned versions and commits
results/         RESULTS.md, summary.json, tables/*.csv, raw/*.jsonl.gz, validation/
tests/           pytest suite and fixtures
```

## License

MIT
