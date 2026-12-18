// In the disposable, network-isolated test instance only.
const fs = require("node:fs");
const workflow = JSON.parse(fs.readFileSync("/workflow/competitive-analysis.json", "utf8"));
workflow.id = "PackIntelxTest01";
const credentials = [
  { id: "PackIntelxCred01", name: "Test API", type: "httpHeaderAuth",
    data: { name: "X-Workflow-Key", value: "mock-workflow" } },
  { id: "PackIntelxCred02", name: "Test Search", type: "httpHeaderAuth",
    data: { name: "Authorization", value: "Bearer mock-search" } }
];
for (const node of workflow.nodes.filter(n => n.type.endsWith("httpRequest"))) {
  const search = node.name === "Search Tavily";
  if (search) node.parameters.url = "http://api:8000/mock-search";
  const { id, name } = credentials[Number(search)];
  node.credentials = { httpHeaderAuth: { id, name } };
}
fs.writeFileSync("/tmp/mock-credentials.json", JSON.stringify(credentials));
fs.writeFileSync("/tmp/workflow.json", JSON.stringify([workflow]));
