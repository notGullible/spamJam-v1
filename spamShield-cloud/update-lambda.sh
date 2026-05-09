#!/usr/bin/env bash
set -euo pipefail

AWS_REGION="${AWS_REGION:-ap-south-1}"
LAMBDA_NAME="${LAMBDA_NAME:-spamjam-training-trigger}"

echo "Updating Lambda function code..."
cd lambda/
zip -f function.zip lambda_function.py 2>/dev/null || zip function.zip lambda_function.py
cd ..

aws lambda update-function-code \
    --function-name "$LAMBDA_NAME" \
    --zip-file fileb://lambda/function.zip \
    --region "$AWS_REGION"

echo "Lambda ${LAMBDA_NAME} updated."