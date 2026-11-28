use rmcp::{tool, tool_router, handler::server::wrapper::Parameters};

#[derive(Debug, serde::Deserialize, schemars::JsonSchema)]
pub struct SumRequest {
    /// The first number
    pub a: i32,
    #[schemars(description = "The second number")]
    pub b: Option<i32>,
}

#[tool_router]
impl Calculator {
    #[tool(description = "Add two numbers")]
    async fn sum(&self, Parameters(SumRequest { a, b }): Parameters<SumRequest>) -> String {
        String::new()
    }

    /// Remove everything.
    #[tool(name = "wipe_all", annotations(destructive_hint = true))]
    async fn wipe(&self) -> String {
        String::new()
    }
}
