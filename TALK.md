# Talk: what MCP servers cost an agent before it does anything

All numbers come from [results/RESULTS.md](results/RESULTS.md) (census of ⟨DATE⟩) and the earlier whittle benchmark.

## Title (max 70 characters)

**Your MCP Server Costs Tokens Before It Does Anything: A Census**

(61 characters)

### Alternates

1. What ⟨N_SERVERS_SHORT⟩ MCP Servers Cost an Agent's Context, Measured
2. Tool Definitions Are the Biggest Bill: An MCP Server Census
3. The Hidden Prompt in Every MCP Server

## Abstract (~900 characters)

Asish Kumar measured where a coding agent's input tokens go and found that tool definitions, not tool
output, were 71–74% of every request. The next question was what MCP servers add. He extracted the
tool definitions of ⟨N_SERVERS⟩ MCP servers from ⟨N_REPOS⟩ open source repositories, found through the
official registry, GitHub and vendor lists, without running their code, and checked the extractor
against live `tools/list` output from twelve first-party servers. The median server costs ⟨MEDIAN_TOK⟩
tokens on every request; ⟨PCT_10K⟩% cost more than 10,000. ⟨PCT_PARAM_NODESC⟩% of parameters have no
description, ⟨PCT_DESTR_NOHINT⟩% of tools named delete, drop, write or exec declare no safety hints, and
common names like `search` collide across ⟨SEARCH_COLL⟩ servers. The talk walks through the method, the
numbers, a few hand-checked descriptions that address the model directly, and a linter any server
author can run today.

## Benefits to the ecosystem (~900 characters)

MCP adoption has outrun any measurement of what servers cost the agents that load them. This talk gives
server authors, client builders and platform teams numbers they can use: how big tool definitions
really are, which parts of a definition take the space (schemas, not descriptions), how often safety
annotations are missing, and where tool names break provider rules or collide. Every number comes from
an open tool and data set that anyone can re-run, with its limits stated. Attendees leave with a free
linter (`mcpcensus lint`) that reads a `tools/list` dump or a source directory and prints concrete fixes,
a sense of what a reasonable token budget per server looks like, and evidence for client features such
as deferred tool loading, namespacing and confirmation prompts driven by annotations. The method also
shows how to study a large code ecosystem safely, without executing untrusted code.

## Short abstract (~280 characters)

Asish Kumar extracted the tool definitions of ⟨N_SERVERS⟩ MCP servers without running them and
measured each the same way: the median server costs ⟨MEDIAN_TOK⟩ tokens per request, ⟨PCT_10K⟩% cost
over 10,000, and most destructive tools declare no safety hints. Method, numbers and a linter.

## Key numbers

⟨KEY_NUMBERS⟩

## 25-minute outline

1. **(3 min) Where the tokens go.** whittle: 204 Claude Code runs, tool definitions 71–74% of input
   (~11,900 tokens per request), tool output 8–10%. Filesystem + Playwright would add 8,855 more if loaded
   eagerly. So: what do MCP servers cost?
2. **(4 min) Method.** Population (registry, GitHub topics, vendors), static extraction without running
   code (TS/zod, Python ast, Go, Rust), what "tokens" means here, and why not to run 2,500 strangers'
   servers. Validation: twelve first-party servers in locked-down containers, 258/258 live tools found,
   91.8% of live tokens recovered; static finds opt-in tools too.
3. **(6 min) Size.** Distribution of tools and tokens per server, the long tail (servers with hundreds
   of tools), what a typical stack adds, and which part of a definition is heavy (schemas vs
   descriptions). GitHub's server: 46 tools / 11k tokens by default, 94 tools / 24k with every toolset.
4. **(5 min) Quality.** Missing and one-word descriptions, undocumented parameters, names that the
   Anthropic and OpenAI APIs reject, collisions between popular servers.
5. **(4 min) Safety signals.** Annotation adoption by language and SDK, destructive-named tools without
   hints, mcp-go's default `destructiveHint: true` on read tools, and descriptions that talk to the model
   (hand-checked examples, including a reference server telling the model it now has internet access).
6. **(3 min) What to do.** Lint in CI, budget per server, use annotations, prefix names, keep reference
   material out of descriptions; for clients: defer schemas, namespace, show tool arguments. Limits of
   the study.

## Events it suits

- AGNTCon + MCPCon North America (CFP closes 18 January 2027): MCP-specific, data-driven.
- AI Engineer Europe (CFP closes 31 December 2026): agent engineering and context cost.
- NDC Oslo (CFP closes 17 January 2027): developer-facing, practical tooling track.
- DevSum, and other AI engineering or developer conferences with an agents or tooling track.
