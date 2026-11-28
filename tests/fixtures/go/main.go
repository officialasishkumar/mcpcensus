package main

import (
	"github.com/mark3labs/mcp-go/mcp"
	sdk "github.com/modelcontextprotocol/go-sdk/mcp"
)

const listDesc = "List " + "issues in a repository"

func tools(t func(string, string) string) {
	a := mcp.NewTool("list_issues",
		mcp.WithDescription(t("TOOL_LIST_ISSUES", listDesc)),
		mcp.WithString("owner", mcp.Required(), mcp.Description("Repository owner")),
		mcp.WithNumber("per_page", mcp.Description("Results per page"), mcp.Min(1), mcp.Max(100)),
		mcp.WithString("state", mcp.Enum("open", "closed")),
		mcp.WithReadOnlyHintAnnotation(true),
	)
	b := mcp.NewTool("delete_repo", mcp.WithDescription(`Delete a repository.`), mcp.WithString("repo", mcp.Required()))
	_ = a
	_ = b
}

type GreetArgs struct {
	Name  string `json:"name" jsonschema:"the person to greet"`
	Times int    `json:"times,omitempty"`
}

func register(s *sdk.Server) {
	sdk.AddTool(s, &mcp.Tool{Name: "greet", Description: "Say hi"}, greet)
}

func greet(ctx context.Context, req *sdk.CallToolRequest, args GreetArgs) (*sdk.CallToolResult, any, error) {
	return nil, nil, nil
}
