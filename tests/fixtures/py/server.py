from typing import Annotated, Literal, Optional
from enum import Enum
from pydantic import BaseModel, Field
from mcp.server.fastmcp import FastMCP, Context
from mcp.types import Tool, ToolAnnotations

mcp = FastMCP("demo")


@mcp.tool()
def search_docs(query: str, limit: int = 10, kind: Literal["api", "guide"] = "api", ctx: Context = None) -> str:
    """Search the documentation."""
    return ""


@mcp.tool(name="drop_table", annotations=ToolAnnotations(destructiveHint=True))
async def drop(table: Annotated[str, Field(description="Table to drop")], cascade: Optional[bool] = None) -> str:
    return ""


class GitTools(str, Enum):
    STATUS = "git_status"


class Fetch(BaseModel):
    """Parameters for fetching a URL."""
    url: str = Field(description="URL to fetch")
    max_length: Annotated[int, Field(default=5000, gt=0, lt=1000000, description="Maximum characters")]


def list_tools():
    return [
        Tool(name=GitTools.STATUS, description="Shows the working tree status", inputSchema=Fetch.model_json_schema()),
    ]
