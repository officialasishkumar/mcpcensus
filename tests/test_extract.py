import json
from pathlib import Path

from mcpcensus import goextract, pyextract, rsextract
from mcpcensus.cparse import FileCtx, Project
from mcpcensus.extract import extract_dir, group_servers
from mcpcensus.jsextract import extract_project as js_extract

FIX = Path(__file__).parent / "fixtures"


def by_name(tools):
    return {t["name"]: t for t in tools}


def test_ts_patterns():
    files = [FileCtx(str(p), p.read_text()) for p in sorted((FIX / "ts").glob("*.ts"))]
    tools = by_name(js_extract(Project(files)))
    assert set(tools) == {"read_file", "delete_file", "list_things", "ping", "find"}
    rf = tools["read_file"]
    assert rf["description"] == "Read a file from disk."  # template literal with a constant
    assert rf["inputSchema"]["properties"]["path"] == {"type": "string", "description": "Path to the file"}
    assert rf["inputSchema"]["properties"]["lines"] == {"type": "integer", "minimum": 1}
    assert rf["inputSchema"]["required"] == ["path"]
    df = tools["delete_file"]
    assert df["description"] == "Delete a file. Cannot be undone."
    assert df["annotations"] == {"destructiveHint": True}
    assert df["inputSchema"]["properties"]["mode"] == {"type": "string", "enum": ["soft", "hard"], "default": "soft"}
    assert tools["list_things"]["description"] == "List things.\n  Indented."  # TS enum name + dedent
    assert tools["ping"]["inputSchema"]["properties"]["host"]["anyOf"][1] == {"type": "null"}
    assert tools["find"]["inputSchema"]["properties"]["filter"]["description"] == "filter"


def test_python_fastmcp_and_lowlevel():
    src = {"server.py": (FIX / "py" / "server.py").read_text()}
    tools = by_name(pyextract.extract_project(src))
    s = tools["search_docs"]
    assert s["description"] == "Search the documentation."
    assert s["inputSchema"] == {
        "properties": {
            "query": {"type": "string", "title": "Query"},
            "limit": {"type": "integer", "default": 10, "title": "Limit"},
            "kind": {"enum": ["api", "guide"], "type": "string", "default": "api", "title": "Kind"},
        },
        "required": ["query"],
        "title": "search_docsArguments",
        "type": "object",
    }
    d = tools["drop_table"]
    assert d["annotations"] == {"destructiveHint": True}
    assert d["inputSchema"]["properties"]["table"]["description"] == "Table to drop"
    assert d["inputSchema"]["required"] == ["table"]
    g = tools["git_status"]
    assert g["inputSchema"]["description"] == "Parameters for fetching a URL."
    assert g["inputSchema"]["properties"]["max_length"]["exclusiveMinimum"] == 0
    assert g["inputSchema"]["required"] == ["url"]


def test_go_mcpgo_and_gosdk():
    src = {"main.go": (FIX / "go" / "main.go").read_text()}
    files = [FileCtx(p, s, "go") for p, s in src.items()]
    tools = by_name(goextract.extract_project(Project(files), src))
    li = tools["list_issues"]
    assert li["description"] == "List issues in a repository"
    assert li["inputSchema"]["properties"]["per_page"] == {"type": "number", "description": "Results per page", "minimum": 1, "maximum": 100}
    assert li["inputSchema"]["properties"]["state"]["enum"] == ["open", "closed"]
    assert li["inputSchema"]["required"] == ["owner"]
    assert li["_explicit_annotations"] == {"readOnlyHint": True}
    dr = tools["delete_repo"]
    assert dr["_explicit_annotations"] == {}
    assert dr["annotations"]["destructiveHint"] is True  # mcp-go default
    gr = tools["greet"]
    assert gr["inputSchema"]["properties"]["name"] == {"type": "string", "description": "the person to greet"}
    assert gr["inputSchema"]["required"] == ["name"]


def test_rust_rmcp():
    src = {"main.rs": (FIX / "rs" / "main.rs").read_text()}
    tools = by_name(rsextract.extract_project(src))
    s = tools["sum"]
    assert s["description"] == "Add two numbers"
    assert s["inputSchema"]["properties"]["a"]["description"] == "The first number"
    assert s["inputSchema"]["properties"]["b"]["description"] == "The second number"
    assert s["inputSchema"]["required"] == ["a"]
    w = tools["wipe_all"]
    assert w["description"] == "Remove everything."
    assert w["annotations"] == {"destructiveHint": True}


def test_extract_dir_groups_and_detects_sdk():
    ex = extract_dir(FIX / "go")
    assert ex["sdks"] == {"go": ["mark3labs/mcp-go"]}
    servers = group_servers(ex)
    assert len(servers) == 1
    assert {t["name"] for t in servers[0]["tools"]} == {"list_issues", "delete_repo", "greet"}


def test_no_code_is_executed(tmp_path):
    # A file that would have side effects if imported or run.
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = ["mcp>=1"]\n')
    marker = tmp_path / "PWNED"
    (tmp_path / "evil.py").write_text(
        f"open({str(marker)!r}, 'w').write('x')\nfrom mcp.server.fastmcp import FastMCP\nmcp = FastMCP('x')\n"
        "@mcp.tool()\ndef hello(name: str) -> str:\n    'Say hello.'\n    return name\n")
    ex = extract_dir(tmp_path)
    assert [t["name"] for t in ex["tools"]] == ["hello"]
    assert not marker.exists()
    json.dumps(ex["tools"])  # serialisable


def test_parameters_shadow_module_constants():
    src = '''
const name = "wrong_name";
const description = "Top-level description.";
function register(server, name, title) {
  server.registerTool(name, { title, description }, async () => ({}));
}
server.registerTool("right_name", { description }, async () => ({}));
'''
    tools = js_extract(Project([FileCtx("a.ts", src)]))
    names = [t["name"] for t in tools]
    assert "wrong_name" not in names  # `name` is a parameter there, not the constant
    assert names == ["right_name"]
    assert tools[0]["description"] == "Top-level description."
