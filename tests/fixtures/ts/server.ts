import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { z } from "zod";
import { ToolName } from "./names";
const server = new McpServer({ name: "x", version: "1" });
const PREFIX = "Read";
server.tool("read_file", `${PREFIX} a file from disk.`, { path: z.string().describe("Path to the file"), lines: z.number().int().min(1).optional() }, async ({ path }) => ({ content: [] }));
server.registerTool("delete_file", {
  title: "Delete",
  description: "Delete a file. " + "Cannot be undone.",
  inputSchema: { path: z.string(), mode: z.enum(["soft", "hard"]).default("soft") },
  annotations: { destructiveHint: true },
}, async () => ({ content: [] }));
const LIST: Tool = {
  name: ToolName.List,
  description: dedent`
    List things.
      Indented.`,
  inputSchema: { type: "object", properties: { q: { type: "string" } }, required: ["q"] },
};
server.setRequestHandler(ListToolsRequestSchema, async () => ({ tools: [LIST, { name: "ping", description: "Ping", inputSchema: zodToJsonSchema(PingArgs) }] }));
const PingArgs = z.object({ host: z.string().url().nullable() });
export class FindTool extends MongoTool {
  public name = "find";
  protected description = "Run a find query";
  protected argsShape = { filter: z.record(z.string(), z.unknown()).optional().describe("filter") };
  static operationType: OperationType = "read";
  protected async execute(): Promise<X> { return { name: "nope", inputSchema: {} }; }
}
