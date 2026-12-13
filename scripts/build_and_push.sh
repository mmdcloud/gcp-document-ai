#!/usr/bin/env bash
set -euo pipefail

PROJECT_ID="${1:?Usage: $0 <PROJECT_ID> [REGION] [REPO] [TAG]}"
REGION="${2:-us-central1}"
REPO="${3:-ap-pipeline}"
TAG="${4:-latest}"

REGISTRY="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}"

gcloud services enable artifactregistry.googleapis.com --project="${PROJECT_ID}"

if ! gcloud artifacts repositories describe "${REPO}" \
  --location="${REGION}" \
  --project="${PROJECT_ID}" >/dev/null 2>&1; then
  gcloud artifacts repositories create "${REPO}" \
    --repository-format=docker \
    --location="${REGION}" \
    --project="${PROJECT_ID}" \
    --description="Container images for AP Invoice Pipeline services"
fi

gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet

docker build -f services/processor/Dockerfile -t "${REGISTRY}/invoice-processor:${TAG}" .
docker push "${REGISTRY}/invoice-processor:${TAG}"

docker build -f services/hitl_ui/Dockerfile -t "${REGISTRY}/hitl-review-ui:${TAG}" .
docker push "${REGISTRY}/hitl-review-ui:${TAG}"

docker build -f services/retraining/Dockerfile -t "${REGISTRY}/docai-retraining:${TAG}" .
docker push "${REGISTRY}/docai-retraining:${TAG}"

echo "All 3 images pushed to ${REGISTRY} with tag ${TAG}"
