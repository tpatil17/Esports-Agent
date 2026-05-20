#!/usr/bin/env bash
# deploy.sh — Build and deploy the Valorant MCP server to GCP Cloud Run.
#
# Prerequisites:
#   1. gcloud CLI installed and authenticated:  gcloud auth login
#   2. Docker installed and running locally
#   3. gcloud set to your project:  gcloud config set project YOUR_PROJECT_ID
#
# Usage:
#   chmod +x deploy.sh
#   ./deploy.sh
#
# On first run this script creates the secrets in Secret Manager.
# On subsequent runs it just builds and re-deploys.

set -euo pipefail

# ── Config — edit these ────────────────────────────────────────────────────
PROJECT_ID=$(gcloud config get-value project)
REGION="us-central1"
SERVICE_NAME="valorant-mcp"
IMAGE="gcr.io/${PROJECT_ID}/${SERVICE_NAME}"
# ──────────────────────────────────────────────────────────────────────────

echo "Project : $PROJECT_ID"
echo "Region  : $REGION"
echo "Service : $SERVICE_NAME"
echo "Image   : $IMAGE"
echo ""

# ── Step 1: Enable required GCP APIs ──────────────────────────────────────
echo ">>> Enabling GCP APIs..."
gcloud services enable \
  run.googleapis.com \
  secretmanager.googleapis.com \
  containerregistry.googleapis.com \
  --project="$PROJECT_ID"

# ── Step 2: Store secrets in Secret Manager (idempotent) ──────────────────
echo ""
echo ">>> Setting up secrets in Secret Manager..."

create_or_update_secret() {
  local name=$1
  local prompt=$2

  if gcloud secrets describe "$name" --project="$PROJECT_ID" &>/dev/null; then
    echo "Secret '$name' already exists. Skipping creation."
    echo "  To rotate it: gcloud secrets versions add $name --data-file=-"
  else
    echo -n "$prompt: "
    read -rs secret_value
    echo ""
    printf '%s' "$secret_value" | \
      gcloud secrets create "$name" \
        --data-file=- \
        --replication-policy="automatic" \
        --project="$PROJECT_ID"
    echo "Secret '$name' created."
  fi
}

create_or_update_secret "liquipedia-api-key" "Enter your Liquipedia API key"
create_or_update_secret "mcp-api-key"        "Choose an MCP bearer token (share this with your clients)"

# ── Step 3: Grant Cloud Run access to the secrets ─────────────────────────
echo ""
echo ">>> Granting Cloud Run service account access to secrets..."

PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format="value(projectNumber)")
SA="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"

for secret in liquipedia-api-key mcp-api-key; do
  gcloud secrets add-iam-policy-binding "$secret" \
    --member="$SA" \
    --role="roles/secretmanager.secretAccessor" \
    --project="$PROJECT_ID" \
    --quiet
done

# ── Step 4: Build and push the Docker image ───────────────────────────────
echo ""
echo ">>> Building Docker image (linux/amd64 for Cloud Run)..."
docker build --platform linux/amd64 -t "$IMAGE" .

echo ""
echo ">>> Pushing image to Google Container Registry..."
docker push "$IMAGE"

# ── Step 5: Deploy to Cloud Run ───────────────────────────────────────────
echo ""
echo ">>> Deploying to Cloud Run..."
gcloud run deploy "$SERVICE_NAME" \
  --image="$IMAGE" \
  --region="$REGION" \
  --platform="managed" \
  --allow-unauthenticated \
  --port=8080 \
  --set-secrets="LIQUIPEDIA_API_KEY=liquipedia-api-key:latest,MCP_API_KEY=mcp-api-key:latest" \
  --project="$PROJECT_ID"

# ── Done ──────────────────────────────────────────────────────────────────
echo ""
SERVICE_URL=$(gcloud run services describe "$SERVICE_NAME" \
  --region="$REGION" \
  --project="$PROJECT_ID" \
  --format="value(status.url)")

echo "=============================================="
echo " Deployment complete!"
echo " Service URL : $SERVICE_URL"
echo " SSE endpoint: $SERVICE_URL/sse"
echo ""
echo " Share with your friend — they add this to their .mcp.json:"
echo ""
echo "  {"
echo "    \"mcpServers\": {"
echo "      \"valorant-esports\": {"
echo "        \"url\": \"$SERVICE_URL/sse\","
echo "        \"headers\": { \"Authorization\": \"Bearer <mcp-api-key>\" }"
echo "      }"
echo "    }"
echo "  }"
echo "=============================================="
