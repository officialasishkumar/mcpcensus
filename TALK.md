# Talk: what MCP servers cost an agent before it does anything

All numbers come from [results/RESULTS.md](results/RESULTS.md) (census of 28 November 2026) and the earlier whittle benchmark.

## Title (max 70 characters)

**Your MCP Server Costs Tokens Before It Does Anything: A Census**

(62 characters)

### Alternates

1. What 1,800 MCP Servers Cost an Agent's Context, Measured
2. Tool Definitions Are the Biggest Bill: An MCP Server Census
3. The Hidden Prompt in Every MCP Server

## Abstract (~900 characters)

Asish Kumar measured where a coding agent's input tokens go and found that tool definitions, not tool
output, were 71–74% of its input tokens. The next question was what MCP servers add. He extracted the
tool definitions of 1,802 MCP servers from 1,375 open source repositories, found through the
official registry, GitHub and vendor lists, without running their code, and checked the extractor
against live `tools/list` output from twelve first-party servers. The median server costs 1,952
tokens on every request; 13% cost more than 10,000. 37% of parameters have no
description, 67% of tools named delete, drop, write or exec declare no safety hints, and
common names like `search` collide across 78 repositories. The talk walks through the method, the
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

Asish Kumar extracted the tool definitions of 1,802 MCP servers without running them and
measured each the same way: the median server costs 1,952 tokens per request, 13% cost
over 10,000, and most destructive tools declare no safety hints. Method, numbers and a linter.

## Key numbers

- 1,802 MCP servers in 1,375 open source repositories; 51,975 tools; extracted statically, no code run.
- Median server: 12 tools, **1,952 tokens** of tool definitions on every request (o200k_base).
- **13.0% of servers exceed 10,000 tokens**; 25.5% exceed 5,000; 6.4% (115 servers) exceed 20,000.
- Descriptions are only 35% of the tokens; names and schemas are 65%. Median tool: 128 tokens.
- **37.1% of 160,190 parameters have no description**; half the servers have at least one.
- **66.5% of tools named delete/drop/write/exec (1,820 of 2,737) declare no annotation hints**; overall
  29.8% of tools declare any hint. All 12 first-party servers validated annotate every tool.
- mcp-go defaults: 858 read-style tools are advertised as `destructiveHint: true`.
- 633 tool names in 29 servers are rejected by the Anthropic/OpenAI function-name rule (dots, slashes,
  colons, spaces).
- `search` is a tool name in 78 repositories; 72% of repositories share a tool name with another.
- 865 descriptions (1.7%) address the model; by hand: none says "ignore previous instructions", none hides
  what a tool does, 13 tools steer away from the client's built-in tools; the reference fetch server tells
  the model "this tool now grants you internet access".
- Typical stack measured live: GitHub (default) + Playwright + filesystem + Context7 = 19,172 tokens;
  GitHub alone is 11,173 by default and 24,417 with every toolset.
- Validation: 258/258 live tools found statically; 91.8% of live tokens recovered (median 0.98 per server).
- Context from whittle: Claude Code's own tool definitions were 71–74% of input (~11,900 tokens per
  request); tool output 8–10%.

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
