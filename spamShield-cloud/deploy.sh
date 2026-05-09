#!/usr/bin/env bash
set -euo pipefail

AWS_REGION="${AWS_REGION:-ap-south-1}"
AWS_ACCOUNT_ID="${AWS_ACCOUNT_ID:-$(aws sts get-caller-identity --query Account --output text)}"
REPO_NAME="spamjam-training"
IMAGE_TAG="latest"
ECR_URI="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"
DLC_ACCOUNT_ID="763104351884"
DLC_REGION="us-east-1"

echo "Account ID: ${AWS_ACCOUNT_ID}"
echo "Region: ${AWS_REGION}"

echo "Logging in to SageMaker DLC registry (${DLC_REGION})..."
aws ecr get-login-password --region "$DLC_REGION" | sudo docker login --username AWS --password-stdin "${DLC_ACCOUNT_ID}.dkr.ecr.${DLC_REGION}.amazonaws.com"

echo "Logging in to your ECR registry (${AWS_REGION})..."
aws ecr get-login-password --region "$AWS_REGION" | sudo docker login --username AWS --password-stdin "$ECR_URI"

echo "Creating ECR repository (if not exists)..."
aws ecr describe-repositories --repository-names "$REPO_NAME" --region "$AWS_REGION" 2>/dev/null || \
  aws ecr create-repository --repository-name "$REPO_NAME" --region "$AWS_REGION"

echo "Building Docker image..."
sudo DOCKER_BUILDKIT=0 docker build -t "$REPO_NAME" docker/

echo "Tagging image..."
sudo docker tag "$REPO_NAME:${IMAGE_TAG}" "${ECR_URI}/${REPO_NAME}:${IMAGE_TAG}"

echo "Pushing image to ECR..."
sudo docker push "${ECR_URI}/${REPO_NAME}:${IMAGE_TAG}"

echo ""
echo "Image pushed: ${ECR_URI}/${REPO_NAME}:${IMAGE_TAG}"
echo ""
echo "Set these Lambda environment variables:"
echo "  IMAGE_URI=${ECR_URI}/${REPO_NAME}:${IMAGE_TAG}"
echo "  SAGEMAKER_ROLE_ARN=arn:aws:iam::${AWS_ACCOUNT_ID}:role/SageMakerExecutionRole"
echo "  OUTPUT_S3_PREFIX=s3://your-bucket/spamjam-models"
echo ""
echo "Usage:"
echo "  Upload CSV -> S3 triggers Lambda -> SageMaker training job"
echo "  Get eval results: invoke Lambda with {\"training_job_name\": \"spamjam-training-...\"}"