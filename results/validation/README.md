# Validation of the static extractor

Measured 28 November 2026.

Twelve servers from first-party publishers were run from their published packages inside Docker
(`node:22-slim`, `ghcr.io/astral-sh/uv:python3.12-bookworm-slim`, `ghcr.io/github/github-mcp-server:v2.3.0`)
with `--memory 2g --cpus 2 --cap-drop ALL --security-opt no-new-privileges`, no credentials (GitHub got the
literal placeholder `placeholder-not-a-token`), no host mounts, one container at a time, each removed
afterwards. The client sent `initialize`, `notifications/initialized` and `tools/list` over stdio and saved
the result: [dumps/](dumps/). The specs, with pinned versions and the source commit of each version, are
in [../../validation/servers.json](../../validation/servers.json). Source commits come from npm's
`gitHead` where published (Playwright, chrome-devtools-mcp, azure-devops-mcp), the release tag (GitHub),
or the last commit touching the package directory before the publish time (reference servers, Context7).

The same commit was then extracted statically and compared: [comparison.json](comparison.json).

| server | live tools | static tools | live tools found statically | live tokens | static tokens, same tools | static / live | identical descriptions |
|---|---:|---:|---:|---:|---:|---:|---:|
| filesystem | 16 | 16 | 16 | 2,925 | 2,870 | 0.981 | 16/16 |
| memory | 9 | 9 | 9 | 1,736 | 1,697 | 0.978 | 9/9 |
| sequential-thinking | 1 | 1 | 1 | 489 | 456 | 0.933 | 1/1 |
| everything | 16 | 25 | 16 | 1,721 | 1,527 | 0.887 | 16/16 |
| fetch (Python) | 1 | 1 | 1 | 296 | 295 | 0.997 | 1/1 |
| git (Python) | 14 | 14 | 14 | 1,525 | 1,525 | 1.000 | 14/14 |
| time (Python) | 3 | 3 | 3 | 476 | 484 | 1.017 | 3/3 |
| github (Go, all toolsets) | 94 | 122 | 94 | 24,417 | 20,276 | 0.830 | 92/94 |
| playwright | 25 | 84 | 25 | 3,938 | 3,873 | 0.983 | 25/25 |
| chrome-devtools | 33 | 71 | 33 | 6,922 | 6,257 | 0.904 | 27/33 |
| context7 | 2 | 8 | 2 | 1,136 | 1,184 | 1.042 | 1/2 |
| azure-devops | 44 | 44 | 44 | 16,981 | 17,016 | 1.002 | 44/44 |
| **all** | **258** | **398** | **258** | **62,562** | **57,460** | **0.918** | **249/258** |

What this shows:

- **Recall of tools: 258 of 258.** Every tool a live server listed was found in its source.
- **Token agreement for the same tools: 0.918 pooled, 0.982 median per server.** Static extraction
  undercounts slightly. The two largest gaps have known causes: github-mcp-server builds some schemas
  imperatively (`schema.Properties["fields"] = ...`, `WithPagination(schema)`), which the extractor does
  not follow; chrome-devtools-mcp adds a `pageId` parameter to page-scoped tools at runtime.
- **Static extraction over-counts tools that are off by default.** Five servers define tools behind
  options: Playwright's opt-in capabilities (84 in source, 25 by default), chrome-devtools-mcp's
  experimental and category flags (71 vs 33), github-mcp-server's remote-only and feature-flagged tools
  (122 vs 94 with every toolset on), the reference `everything` server's optional features (25 vs 16) and
  Context7's other modes (8 vs 2). Census numbers per server therefore describe "everything the source
  defines", an upper bound for a default install.
- **GitHub, default configuration:** 46 tools, 11,173 tokens ([extra/github-default.json](extra/github-default.json));
  with `GITHUB_TOOLSETS=all`: 94 tools, 24,417 tokens.
- **Calibration against Claude's tokenizer:** filesystem + Playwright (41 tools) measure 6,863 o200k tokens
  here; the earlier whittle benchmark measured those two servers at 8,855 tokens with Claude's own
  counting (versions differ slightly), about 1.29× more.

Reproduce: `mcpcensus validate --dump` (runs the containers; trusted servers only), then `mcpcensus validate`.
