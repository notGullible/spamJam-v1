#!/usr/bin/env bash
set -euo pipefail

AWS_REGION="${AWS_REGION:-ap-south-1}"
AWS_ACCOUNT_ID="${AWS_ACCOUNT_ID:-$(aws sts get-caller-identity --query Account --output text)}"
BUCKET_NAME="${BUCKET_NAME:-my-new-training-data}"
LAMBDA_NAME="${LAMBDA_NAME:-spamjam-training-trigger}"
ECR_REPO="${ECR_REPO:-spamjam-training-slim}"
IMAGE_TAG="${IMAGE_TAG:-latest}"
IMAGE_URI="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com/${ECR_REPO}:${IMAGE_TAG}"

SAGEMAKER_ROLE_NAME="SageMakerExecutionRole"
LAMBDA_ROLE_NAME="LambdaSageMakerTriggerRole"
EC2_ROLE_NAME="EC2TrainingRole"
EC2_PROFILE_NAME="EC2TrainingProfile"
EC2_SG_NAME="ec2-training-sg"

echo "=== SpamJam AWS Infrastructure Setup ==="
echo "Account: ${AWS_ACCOUNT_ID}"
echo "Region:  ${AWS_REGION}"
echo "Bucket:  ${BUCKET_NAME}"
echo "Image:   ${IMAGE_URI}"
echo ""

# ── 1. Create SageMaker Execution Role ──
echo "[1/7] Creating SageMaker execution role..."
if aws iam get-role --role-name "$SAGEMAKER_ROLE_NAME" 2>/dev/null; then
    echo "  Role already exists"
else
    aws iam create-role \
        --role-name "$SAGEMAKER_ROLE_NAME" \
        --assume-role-policy-document '{
            "Version": "2012-10-17",
            "Statement": [{"Effect": "Allow", "Principal": {"Service": "sagemaker.amazonaws.com"}, "Action": "sts:AssumeRole"}]
        }'
    aws iam attach-role-policy \
        --role-name "$SAGEMAKER_ROLE_NAME" \
        --policy-arn arn:aws:iam::aws:policy/AmazonSageMakerFullAccess
    aws iam put-role-policy \
        --role-name "$SAGEMAKER_ROLE_NAME" \
        --policy-name S3Access \
        --policy-document "{
            \"Version\": \"2012-10-17\",
            \"Statement\": [
                {\"Effect\": \"Allow\", \"Action\": [\"s3:GetObject\", \"s3:ListBucket\"], \"Resource\": [\"arn:aws:s3:::${BUCKET_NAME}\", \"arn:aws:s3:::${BUCKET_NAME}/*\"]},
                {\"Effect\": \"Allow\", \"Action\": [\"s3:PutObject\", \"s3:GetObject\"], \"Resource\": [\"arn:aws:s3:::${BUCKET_NAME}/models/*\"]}
            ]
        }"
    echo "  Created ${SAGEMAKER_ROLE_NAME}"
fi
SAGEMAKER_ROLE_ARN="arn:aws:iam::${AWS_ACCOUNT_ID}:role/${SAGEMAKER_ROLE_NAME}"

# ── 2. Create Lambda Execution Role ──
echo "[2/7] Creating Lambda execution role..."
LAMBDA_ROLE_CREATED=false
if aws iam get-role --role-name "$LAMBDA_ROLE_NAME" 2>/dev/null; then
    echo "  Role already exists"
else
    aws iam create-role \
        --role-name "$LAMBDA_ROLE_NAME" \
        --assume-role-policy-document '{
            "Version": "2012-10-17",
            "Statement": [{"Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"}]
        }'
    aws iam attach-role-policy \
        --role-name "$LAMBDA_ROLE_NAME" \
        --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole
    aws iam attach-role-policy \
        --role-name "$LAMBDA_ROLE_NAME" \
        --policy-arn arn:aws:iam::aws:policy/AmazonSageMakerFullAccess
    aws iam put-role-policy \
        --role-name "$LAMBDA_ROLE_NAME" \
        --policy-name S3ReadAccess \
        --policy-document "{
            \"Version\": \"2012-10-17\",
            \"Statement\": [
                {\"Effect\": \"Allow\", \"Action\": [\"s3:GetObject\", \"s3:ListBucket\"], \"Resource\": [\"arn:aws:s3:::${BUCKET_NAME}\", \"arn:aws:s3:::${BUCKET_NAME}/*\"]}
            ]
        }"
    echo "  Created ${LAMBDA_ROLE_NAME}"
    LAMBDA_ROLE_CREATED=true
fi
LAMBDA_ROLE_ARN="arn:aws:iam::${AWS_ACCOUNT_ID}:role/${LAMBDA_ROLE_NAME}"

if [ "$LAMBDA_ROLE_CREATED" = true ]; then
    echo "  Waiting for IAM (15s)..."
    sleep 15
fi

# ── 3. EC2 infrastructure (for EC2 training mode) ──
echo "[3/7] Setting up EC2 infrastructure..."
echo "  Running ec2/setup.sh..."
BUCKET_NAME="$BUCKET_NAME" bash ec2/setup.sh

# ── 4. Create Lambda function ──
echo "[4/7] Creating Lambda function..."
cd lambda/
zip -f function.zip lambda_function.py 2>/dev/null || zip function.zip lambda_function.py
cd ..

LAMBDA_CREATED=false
if aws lambda get-function --function-name "$LAMBDA_NAME" --region "$AWS_REGION" 2>/dev/null; then
    echo "  Lambda already exists, updating code..."
    aws lambda update-function-code \
        --function-name "$LAMBDA_NAME" \
        --zip-file fileb://lambda/function.zip \
        --region "$AWS_REGION" > /dev/null
else
    aws lambda create-function \
        --function-name "$LAMBDA_NAME" \
        --runtime python3.12 \
        --role "$LAMBDA_ROLE_ARN" \
        --handler lambda_function.lambda_handler \
        --zip-file fileb://lambda/function.zip \
        --timeout 120 \
        --region "$AWS_REGION" \
        --environment "Variables={IMAGE_URI=${IMAGE_URI},SAGEMAKER_ROLE_ARN=${SAGEMAKER_ROLE_ARN},OUTPUT_S3_PREFIX=s3://${BUCKET_NAME}/models,TRAINING_BACKEND=ec2,DEPLOY_REGION=${AWS_REGION}}" > /dev/null
    echo "  Created ${LAMBDA_NAME}"
    LAMBDA_CREATED=true
fi

if [ "$LAMBDA_CREATED" = true ]; then
    echo "  Waiting for Lambda (10s)..."
    sleep 10
fi

# ── 5. ECR permission for SageMaker ──
echo "[5/7] Configuring ECR permissions..."
aws ecr set-repository-policy \
    --repository-name "$ECR_REPO" \
    --region "$AWS_REGION" \
    --policy-text "{
        \"Version\": \"2012-10-17\",
        \"Statement\": [{
            \"Effect\": \"Allow\",
            \"Principal\": {\"AWS\": \"${SAGEMAKER_ROLE_ARN}\"},
            \"Action\": [\"ecr:BatchGetImage\", \"ecr:GetDownloadUrlForLayer\", \"ecr:GetAuthorizationToken\"]
        }]
    }" 2>/dev/null || echo "  ECR policy already set"

echo ""
echo "=== Setup Complete ==="
echo ""
echo "Backend: EC2 Spot (t3.medium)"
echo ""
echo "Quick start:"
echo "  1. Build & push image:   ./deploy-slim.sh"
echo "  2. Upload CSV:           aws s3 cp data.csv s3://${BUCKET_NAME}/feedback/data.csv"
echo "  3. Check EC2:            aws ec2 describe-instances --filters Name=tag:purpose,Values=training"
echo "  4. View model output:    aws s3 ls s3://${BUCKET_NAME}/models/"
echo ""
echo "To switch to SageMaker (when quota approved):"
echo "  aws lambda update-function-configuration --function-name ${LAMBDA_NAME} --environment ...TRAINING_BACKEND=sagemaker..."
echo ""
echo "Lambda env vars:"
echo "  TRAINING_BACKEND=ec2"
echo "  IMAGE_URI=${IMAGE_URI}"
echo "  SAGEMAKER_ROLE_ARN=${SAGEMAKER_ROLE_ARN}"
echo "  OUTPUT_S3_PREFIX=s3://${BUCKET_NAME}/models"