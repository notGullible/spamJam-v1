#!/usr/bin/env bash
set -euo pipefail

AWS_REGION="${AWS_REGION:-ap-south-1}"
AWS_ACCOUNT_ID="${AWS_ACCOUNT_ID:-$(aws sts get-caller-identity --query Account --output text)}"
BUCKET_NAME="${BUCKET_NAME:-my-new-training-data}"

ROLE_NAME="EC2TrainingRole"
INSTANCE_PROFILE_NAME="EC2TrainingProfile"
SG_NAME="ec2-training-sg"

echo "=== EC2 Training Infrastructure Setup ==="
echo "Account: ${AWS_ACCOUNT_ID}"
echo "Region:  ${AWS_REGION}"
echo ""

# ── 1. Find default VPC and subnet ──
echo "[1/4] Finding default VPC and subnet..."
VPC_ID=$(aws ec2 describe-vpcs --filters "Name=isDefault,Values=true" --region "$AWS_REGION" --query 'Vpcs[0].VpcId' --output text)
SUBNET_ID=$(aws ec2 describe-subnets --filters "Name=vpc-id,Values=${VPC_ID}" --region "$AWS_REGION" --query 'Subnets[0].SubnetId' --output text)
echo "  VPC:    ${VPC_ID}"
echo "  Subnet: ${SUBNET_ID}"

# ── 2. Create security group ──
echo "[2/4] Creating security group..."
if aws ec2 describe-security-groups --group-names "$SG_NAME" --region "$AWS_REGION" 2>/dev/null; then
    SG_ID=$(aws ec2 describe-security-groups --group-names "$SG_NAME" --region "$AWS_REGION" --query 'SecurityGroups[0].GroupId' --output text)
    echo "  Security group already exists: ${SG_ID}"
else
    SG_ID=$(aws ec2 create-security-group \
        --group-name "$SG_NAME" \
        --description "Outbound access for training EC2" \
        --vpc-id "$VPC_ID" \
        --region "$AWS_REGION" \
        --query 'GroupId' --output text)
    aws ec2 authorize-security-group-egress \
        --group-id "$SG_ID" \
        --protocol -1 --port -1 \
        --cidr 0.0.0.0/0 \
        --region "$AWS_REGION" 2>/dev/null || echo "    (egress rule already exists)"
    echo "  Created: ${SG_ID}"
fi

# ── 3. Create IAM role for EC2 ──
echo "[3/4] Creating IAM role..."
if aws iam get-role --role-name "$ROLE_NAME" 2>/dev/null; then
    echo "  Role already exists"
else
    aws iam create-role \
        --role-name "$ROLE_NAME" \
        --assume-role-policy-document '{
            "Version":"2012-10-17",
            "Statement":[{
                "Effect":"Allow",
                "Principal":{"Service":"ec2.amazonaws.com"},
                "Action":"sts:AssumeRole"
            }]
        }'

    aws iam attach-role-policy \
        --role-name "$ROLE_NAME" \
        --policy-arn arn:aws:iam::aws:policy/AmazonEC2ContainerRegistryReadOnly

    aws iam put-role-policy \
        --role-name "$ROLE_NAME" \
        --policy-name S3Access \
        --policy-document "{
            \"Version\":\"2012-10-17\",
            \"Statement\":[
                {\"Effect\":\"Allow\",\"Action\":[\"s3:GetObject\",\"s3:ListBucket\"],\"Resource\":[\"arn:aws:s3:::${BUCKET_NAME}\",\"arn:aws:s3:::${BUCKET_NAME}/*\"]},
                {\"Effect\":\"Allow\",\"Action\":[\"s3:PutObject\"],\"Resource\":[\"arn:aws:s3:::${BUCKET_NAME}/models/*\"]}
            ]
        }"

    aws iam put-role-policy \
        --role-name "$ROLE_NAME" \
        --policy-name SelfTerminate \
        --policy-document "{
            \"Version\":\"2012-10-17\",
            \"Statement\":[{
                \"Effect\":\"Allow\",
                \"Action\":[\"ec2:TerminateInstances\"],
                \"Resource\":\"arn:aws:ec2:${AWS_REGION}:${AWS_ACCOUNT_ID}:instance/*\"
            }]
        }"

    echo "  Created ${ROLE_NAME}"
fi

# Create instance profile
if aws iam get-instance-profile --instance-profile-name "$INSTANCE_PROFILE_NAME" 2>/dev/null; then
    echo "  Instance profile already exists"
else
    aws iam create-instance-profile --instance-profile-name "$INSTANCE_PROFILE_NAME"
    aws iam add-role-to-instance-profile \
        --instance-profile-name "$INSTANCE_PROFILE_NAME" \
        --role-name "$ROLE_NAME"
    echo "  Created ${INSTANCE_PROFILE_NAME}"
fi

# ── 4. Create EC2 Spot service-linked role ──
echo "[4/5] Creating EC2 Spot service-linked role..."
aws iam create-service-linked-role --aws-service-name spot.amazonaws.com 2>/dev/null \
    && echo "  Created AWSServiceRoleForEC2Spot" \
    || echo "  AWSServiceRoleForEC2Spot already exists"

# ── 5. Update Lambda permissions ──
echo "[5/5] Updating Lambda role to allow EC2 launch..."
LAMBDA_ROLE_NAME="LambdaSageMakerTriggerRole"

aws iam put-role-policy \
    --role-name "$LAMBDA_ROLE_NAME" \
    --policy-name EC2Launch \
    --policy-document "{
        \"Version\":\"2012-10-17\",
        \"Statement\":[
            {
                \"Effect\":\"Allow\",
                \"Action\":[
                    \"ec2:RunInstances\",
                    \"ec2:CreateTags\",
                    \"ec2:CreateNetworkInterface\",
                    \"ec2:DescribeNetworkInterfaces\",
                    \"ec2:DescribeInstances\",
                    \"ec2:DescribeImages\",
                    \"ec2:DescribeSubnets\",
                    \"ec2:DescribeSecurityGroups\",
                    \"ec2:DescribeVpcs\",
                    \"ec2:DeleteNetworkInterface\",
                    \"ec2:AttachNetworkInterface\"
                ],
                \"Resource\":\"*\"
            },
            {
                \"Effect\":\"Allow\",
                \"Action\":\"iam:PassRole\",
                \"Resource\":\"arn:aws:iam::${AWS_ACCOUNT_ID}:role/${ROLE_NAME}\"
            },
            {
                \"Effect\":\"Allow\",
                \"Action\":\"ssm:GetParameter\",
                \"Resource\":\"arn:aws:ssm:${AWS_REGION}::parameter/aws/service/ami-amazon-linux-latest/*\"
            },
            {
                \"Effect\":\"Allow\",
                \"Action\":\"iam:CreateServiceLinkedRole\",
                \"Resource\":\"arn:aws:iam::*:role/aws-service-role/spot.amazonaws.com/*\"
            }
        ]
    }"

# Output config for Lambda env vars
echo ""
echo "=== Setup Complete ==="
echo ""
echo "Update these Lambda environment variables:"
echo "  TRAINING_BACKEND=ec2"
echo "  EC2_SUBNET_ID=${SUBNET_ID}"
echo "  EC2_SECURITY_GROUP_ID=${SG_ID}"
echo "  EC2_IAM_INSTANCE_PROFILE=${INSTANCE_PROFILE_NAME}"
echo "  EC2_INSTANCE_TYPE=c7i-flex.large"
echo "  SPOT_MAX_PRICE=0.05"
echo ""
echo "Or run: ./infra.sh (which sets these automatically)"