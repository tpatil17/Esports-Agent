# Valorant Esports MCP Server

A Model Context Protocol (MCP) server that exposes Valorant esports data from [Liquipedia](https://liquipedia.net/valorant) as tools for LLM agents.

## Overview

The server provides six tools that an LLM agent can call to answer questions about Valorant esports:

| Tool | Description |
|---|---|
| `get_player_info` | Player background — real name, nationality, birthdate, earnings |
| `get_team_info` | Team background — region, status, creation date, earnings |
| `get_team_roster` | Current active roster with roles and join dates |
| `get_tournament_matches` | Fetch and cache all match data for a tournament |
| `get_team_stats` | Win/loss record and scorelines from cached match data |
| `get_player_stats` | Avg kills, deaths, ADR, KAST, agent pick rates from cached match data |

> `get_team_stats` and `get_player_stats` require `get_tournament_matches` to be called first for the relevant tournament.

---

## Project Structure

```
esports-agent/
├── liquipedia_tools.py   # Tool implementations, SQLite caching, rate limiter
├── server.py             # FastMCP server with Bearer token auth middleware
├── Dockerfile            # Container definition
├── deploy.sh             # GCP Cloud Run deployment script
├── requirements.txt      # Python dependencies
└── cache_seed.db         # Pre-populated SQLite cache to reduce API calls
```

---

## Prerequisites

- Python 3.11+
- Docker (for building the container)
- [gcloud CLI](https://cloud.google.com/sdk/docs/install) authenticated and configured
- A [Liquipedia API key](https://liquipedia.net/api-terms-of-use) — register at liquipedia.net
- A GCP project with billing enabled

---

## Running Locally (stdio mode)

```bash
pip install -r requirements.txt

export LIQUIPEDIA_API_KEY=your_liquipedia_api_key

python server.py
```

The server runs in stdio mode and can be connected to any MCP-compatible client.

---

## Deploying to GCP Cloud Run

### 1. Authenticate and set your project

```bash
gcloud auth login
gcloud config set project YOUR_PROJECT_ID
```

### 2. Run the deployment script

```bash
chmod +x deploy.sh
./deploy.sh
```

The script will:
- Enable required GCP APIs (Cloud Run, Secret Manager, Container Registry)
- Prompt you to enter your Liquipedia API key and an MCP bearer token, storing both in Secret Manager
- Build the Docker image for `linux/amd64`
- Push it to Google Container Registry
- Deploy to Cloud Run and print the service URL

### 3. Set up a static outbound IP (required for Liquipedia API)

Liquipedia rate-limits by IP. Cloud Run uses shared egress IPs which can trigger rate limits even with a valid API key. Route outbound traffic through a dedicated static IP:

```bash
# Create VPC and static IP
gcloud compute networks create valorant-vpc --project=YOUR_PROJECT_ID
gcloud compute addresses create valorant-static-ip --region=us-central1 --project=YOUR_PROJECT_ID

# Create router and NAT using the static IP
gcloud compute routers create valorant-router \
  --network=valorant-vpc --region=us-central1 --project=YOUR_PROJECT_ID

gcloud compute routers nats create valorant-nat \
  --router=valorant-router --region=us-central1 \
  --nat-external-ip-pool=valorant-static-ip \
  --nat-all-subnet-ip-ranges --project=YOUR_PROJECT_ID

# Create Serverless VPC Access connector
gcloud services enable vpcaccess.googleapis.com --project=YOUR_PROJECT_ID

gcloud compute networks vpc-access connectors create valorant-connector \
  --region=us-central1 \
  --network=valorant-vpc \
  --range=10.9.0.0/28 \
  --project=YOUR_PROJECT_ID

# Redeploy with VPC connector
gcloud run deploy valorant-mcp \
  --image=gcr.io/YOUR_PROJECT_ID/valorant-mcp \
  --region=us-central1 --platform=managed --allow-unauthenticated \
  --port=8080 --timeout=120 --max-instances=1 \
  --vpc-connector=valorant-connector \
  --vpc-egress=all-traffic \
  --set-secrets="LIQUIPEDIA_API_KEY=liquipedia-api-key:latest,MCP_API_KEY=mcp-api-key:latest" \
  --project=YOUR_PROJECT_ID
```

---

## Connecting an Agent

### MCP client (`.mcp.json`)

```json
{
  "mcpServers": {
    "valorant-esports": {
      "url": "https://YOUR_CLOUD_RUN_URL/mcp",
      "headers": { "Authorization": "Bearer YOUR_MCP_API_KEY" }
    }
  }
}
```

### Python (LangChain + OpenAI)

```python
import asyncio
import nest_asyncio
nest_asyncio.apply()

from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_openai import ChatOpenAI
from langgraph.prebuilt import create_react_agent

client = MultiServerMCPClient({
    "valorant": {
        "url": "https://YOUR_CLOUD_RUN_URL/mcp",
        "transport": "streamable_http",
        "headers": {"Authorization": "Bearer YOUR_MCP_API_KEY"},
    }
})

async def build_agent():
    tools = await client.get_tools()
    llm = ChatOpenAI(model="gpt-4o", temperature=0)
    return create_react_agent(llm, tools)

agent = asyncio.run(build_agent())
```

---

## Caching

API responses are cached in SQLite at `/tmp/cache.db` on the server instance. `cache_seed.db` is a pre-populated cache baked into the Docker image — it seeds `/tmp/cache.db` on first startup so common queries are served instantly without hitting the Liquipedia API.

The Liquipedia API allows **60 requests per hour**. The server enforces a 65-second delay between API calls to stay within this limit.

---

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `LIQUIPEDIA_API_KEY` | Yes | Liquipedia API key for authenticated requests |
| `MCP_API_KEY` | Yes (SSE/cloud mode) | Bearer token clients must send in the `Authorization` header |
| `PORT` | No | Port to listen on in SSE mode (default: `8080`) |

## Agent Evaluation
The file main.ipynb contains a detail evaluation of the esports-agent. The agent is evaluated on 50 human generated Valorant tournament related questions and the answers are evaluated against ground truth answers using an LLM as a judge
