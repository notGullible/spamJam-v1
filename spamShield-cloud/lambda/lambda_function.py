import base64
import json
import logging
import os
import time

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

sagemaker_client = boto3.client("sagemaker")
ec2_client = boto3.client("ec2")

IMAGE_URI = os.environ.get("IMAGE_URI")
SAGEMAKER_ROLE_ARN = os.environ.get("SAGEMAKER_ROLE_ARN")
OUTPUT_S3_PREFIX = os.environ.get("OUTPUT_S3_PREFIX", "s3://spamjam-models/output")
INSTANCE_TYPE = os.environ.get("INSTANCE_TYPE", "ml.m5.large")
INSTANCE_COUNT = int(os.environ.get("INSTANCE_COUNT", "1"))
VOLUME_SIZE_GB = int(os.environ.get("VOLUME_SIZE_GB", "30"))

TRAINING_BACKEND = os.environ.get("TRAINING_BACKEND", "sagemaker")
AWS_REGION = os.environ.get("DEPLOY_REGION", "ap-south-1")
EC2_INSTANCE_TYPE = os.environ.get("EC2_INSTANCE_TYPE", "c7i-flex.large")
EC2_SUBNET_ID = os.environ.get("EC2_SUBNET_ID")
EC2_SECURITY_GROUP_ID = os.environ.get("EC2_SECURITY_GROUP_ID")
EC2_IAM_INSTANCE_PROFILE = os.environ.get("EC2_IAM_INSTANCE_PROFILE")
SPOT_MAX_PRICE = os.environ.get("SPOT_MAX_PRICE", "0.05")

DEFAULT_HYPERPARAMETERS = {
    "model_name": json.dumps("answerdotai/ModernBERT-base"),
    "text_column": json.dumps("Msg"),
    "label_column": json.dumps("Label"),
    "num_labels": json.dumps(2),
    "num_hidden_layers": json.dumps(3),
    "max_length": json.dumps(128),
    "epochs": json.dumps(2),
    "train_batch_size": json.dumps(1),
    "eval_batch_size": json.dumps(2),
    "learning_rate": json.dumps(5e-5),
    "weight_decay": json.dumps(0.01),
    "eval_ratio": json.dumps(0.3),
    "gradient_accumulation_steps": json.dumps(8),
    "fp16": json.dumps("false"),
}

METRIC_DEFINITIONS = [
    {"Name": "accuracy", "Regex": "accuracy: ([0-9\\.]+)"},
    {"Name": "precision", "Regex": "precision: ([0-9\\.]+)"},
    {"Name": "recall", "Regex": "recall: ([0-9\\.]+)"},
    {"Name": "f1", "Regex": "f1: ([0-9\\.]+)"},
    {"Name": "eval_accuracy", "Regex": "eval_accuracy: ([0-9\\.]+)"},
    {"Name": "eval_f1", "Regex": "eval_f1: ([0-9\\.]+)"},
    {"Name": "eval_loss", "Regex": "eval_loss: ([0-9\\.]+)"},
    {"Name": "train_loss", "Regex": "train_loss: ([0-9\\.]+)"},
]

EC2_USER_DATA = """#!/bin/bash

BUCKET_NAME="{bucket_name}"
CSV_KEY="{csv_key}"
OUTPUT_PREFIX="{output_prefix}"
IMAGE_URI="{image_uri}"
AWS_REGION="{aws_region}"
JOB_NAME="{job_name}"
PAUSE_SECONDS="{pause_seconds}"

LOG_DIR="/tmp/training"
LOG_FILE="$LOG_DIR/training.log"
INSTANCE_ID=""
TRAINING_OK=false

get_instance_id() {{
    local TOKEN
    TOKEN=$(curl -s -X PUT "http://169.254.169.254/latest/api/token" \\
        -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
    INSTANCE_ID=$(curl -s -H "X-aws-ec2-metadata-token: $TOKEN" \\
        http://169.254.169.254/latest/meta-data/instance-id)
}}

log() {{
    local msg="[$(date '+%Y-%m-%d %H:%M:%S')] $*"
    echo "$msg" | tee -a "$LOG_FILE"
}}

upload_logs() {{
    get_instance_id 2>/dev/null || true
    local log_prefix="${{OUTPUT_PREFIX}}/${{JOB_NAME}}/logs"
    local status="failure"
    if [ "$TRAINING_OK" = true ]; then
        status="success"
    fi
    log "Uploading logs to ${{log_prefix}}/"
    {{
        log "Instance ID: ${{INSTANCE_ID:-unknown}}"
        log "Status: $status"
        log "--- System Info ---"
        free -h
        echo ""
        df -h /
        echo ""
        cat /sys/fs/cgroup/memory/memory.limit_in_bytes 2>/dev/null && echo "" || true
    }} >> "$LOG_FILE"
    aws s3 cp "$LOG_FILE" "${{log_prefix}}/training.log" --region "$AWS_REGION" || true
    docker info 2>/dev/null > "$LOG_DIR/docker-info.log" || true
    aws s3 cp "$LOG_DIR/docker-info.log" "${{log_prefix}}/docker-info.log" --region "$AWS_REGION" || true
    printf '{{"job_name":"%s","instance_id":"%s","status":"%s","timestamp":"%s"}}\n' \
        "${{JOB_NAME}}" "${{INSTANCE_ID:-unknown}}" "$status" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        > "$LOG_DIR/summary.json"
    aws s3 cp "$LOG_DIR/summary.json" "${{log_prefix}}/summary.json" --region "$AWS_REGION" || true
}}

cleanup() {{
    local exit_code=$?
    log "Cleanup triggered (exit_code=$exit_code, training_ok=$TRAINING_OK)"
    if [ "$exit_code" -ne 0 ] || [ "$TRAINING_OK" != true ]; then
        set +e
    fi
    upload_logs
    log "Terminating instance..."
    get_instance_id
    aws ec2 terminate-instances --instance-ids "${{INSTANCE_ID}}" --region "$AWS_REGION" || true
}}
trap cleanup EXIT

mkdir -p "$LOG_DIR/input" "$LOG_DIR/output" "$LOG_DIR/model"
exec >> "$LOG_FILE" 2>&1

log "=== SpamJam EC2 Training Bootstrap ==="
log "Job:     ${{JOB_NAME}}"
log "Input:   s3://${{BUCKET_NAME}}/${{CSV_KEY}}"
log "Output:  ${{OUTPUT_PREFIX}}"
log "Region:  ${{AWS_REGION}}"
log "Image:   ${{IMAGE_URI}}"

# Start periodic log uploader immediately (syncs every 30s from boot onward)
LOG_PREFIX="${{OUTPUT_PREFIX}}/${{JOB_NAME}}/logs"
aws s3 cp "$LOG_FILE" "${{LOG_PREFIX}}/training.log" --region "$AWS_REGION" 2>&1 || log "WARNING: initial log upload failed"
(
    while true; do
        sleep 30
        aws s3 cp "$LOG_FILE" "${{LOG_PREFIX}}/training.log" --region "$AWS_REGION" 2>&1 || true
    done
) &
LOG_SYNC_PID=$!
log "Log syncer started (PID=$LOG_SYNC_PID), uploading every 30s"

log "Installing packages..."
yum update -y 2>&1 || log "WARNING: yum update had errors (continuing)"
yum install -y docker awscli jq 2>&1 || log "WARNING: package install had errors"

log "Starting Docker..."
systemctl start docker 2>/dev/null || dockerd &
sleep 5
docker info 2>&1 | head -5 || log "WARNING: docker info failed"

log "Logging in to ECR..."
ECR_HOST=$(echo "${{IMAGE_URI}}" | cut -d'/' -f1)
aws ecr get-login-password --region "$AWS_REGION" 2>/dev/null | \\
    docker login --username AWS --password-stdin "${{ECR_HOST}}" 2>&1 || {{
    log "ERROR: ECR login failed"
    exit 1
}}

log "Pulling training image..."
if ! docker pull "${{IMAGE_URI}}" 2>&1; then
    log "ERROR: Docker pull failed"
    exit 1
fi
log "Image pulled successfully"

log "Downloading all CSVs from S3..."
if ! aws s3 cp "s3://${{BUCKET_NAME}}/feedback/" "${{LOG_DIR}}/input/" --recursive --exclude "*" --include "*.csv" --region "$AWS_REGION" 2>&1; then
    log "ERROR: S3 download failed"
    exit 1
fi
log "CSVs downloaded: $(ls -la "${{LOG_DIR}}/input/")"

log "=== Starting training ==="
if [ -n "${{PAUSE_SECONDS}}" ] && [ "${{PAUSE_SECONDS}}" != "0" ]; then
    log "DEBUG: Pausing ${{PAUSE_SECONDS}}s before training (SSH in now)"
    sleep "${{PAUSE_SECONDS}}"
fi
echo ""

if docker run --rm \\
    -v "${{LOG_DIR}}/input:/opt/ml/input/data/train" \\
    -v "${{LOG_DIR}}/output:/opt/ml/output" \\
    -v "${{LOG_DIR}}/model:/opt/ml/model" \\
    "${{IMAGE_URI}}" 2>&1; then
    kill "$LOG_SYNC_PID" 2>/dev/null || true
    log "=== Training complete ==="
    TRAINING_OK=true
else
    kill "$LOG_SYNC_PID" 2>/dev/null || true
    log "ERROR: Training failed inside Docker container"
    exit 1
fi

log "Uploading model to S3..."
if [ "$(ls -A "${{LOG_DIR}}/model" 2>/dev/null)" ]; then
    aws s3 cp "${{LOG_DIR}}/model/" "${{OUTPUT_PREFIX}}/${{JOB_NAME}}/output/model/" --recursive --region "$AWS_REGION" 2>&1 || {{
        log "ERROR: Model upload failed"
        exit 1
    }}
    log "Model uploaded successfully"
else
    log "WARNING: Model directory is empty, nothing to upload"
fi

if [ -f "${{LOG_DIR}}/model/eval_stats.json" ]; then
    aws s3 cp "${{LOG_DIR}}/model/eval_stats.json" \\
        "${{OUTPUT_PREFIX}}/${{JOB_NAME}}/output/model/eval_stats.json" --region "$AWS_REGION" 2>&1 || true
    log "Eval stats uploaded"
fi

log "=== Pipeline complete ==="
"""


def parse_s3_event(event):
    records = event.get("Records", [])
    if not records:
        raise ValueError("No S3 event records found")
    record = records[0]
    bucket = record["s3"]["bucket"]["name"]
    key = record["s3"]["object"]["key"]
    return bucket, key


def create_training_job(event, context):
    bucket, key = parse_s3_event(event)
    logger.info(f"S3 PUT detected: s3://{bucket}/{key}")

    input_s3_uri = f"s3://{bucket}/{key}"
    timestamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    job_name = f"spamjam-training-{timestamp}"

    hyperparameters = {**DEFAULT_HYPERPARAMETERS}
    custom_hps = os.environ.get("HYPERPARAMETERS")
    if custom_hps:
        hyperparameters.update(json.loads(custom_hps))

    training_config = {
        "TrainingJobName": job_name,
        "AlgorithmSpecification": {
            "TrainingImage": IMAGE_URI,
            "TrainingInputMode": "File",
            "MetricDefinitions": METRIC_DEFINITIONS,
        },
        "RoleArn": SAGEMAKER_ROLE_ARN,
        "InputDataConfig": [
            {
                "ChannelName": "train",
                "DataSource": {
                    "S3DataSource": {
                        "S3DataType": "S3Prefix",
                        "S3Uri": input_s3_uri,
                        "S3DataDistributionType": "FullyReplicated",
                    }
                },
                "ContentType": "text/csv",
            }
        ],
        "OutputDataConfig": {"S3OutputPath": OUTPUT_S3_PREFIX},
        "ResourceConfig": {
            "InstanceType": INSTANCE_TYPE,
            "InstanceCount": INSTANCE_COUNT,
            "VolumeSizeInGB": VOLUME_SIZE_GB,
        },
        "HyperParameters": hyperparameters,
        "StoppingCondition": {"MaxRuntimeInSeconds": 86400},
        "Environment": {"SAGEMAKER_PROGRAM": "train.py"},
    }

    logger.info(f"Creating training job with instance_type={INSTANCE_TYPE}, instance_count={INSTANCE_COUNT}")

    try:
        response = sagemaker_client.create_training_job(**training_config)
        logger.info(f"Training job created: {job_name}")
        return {
            "statusCode": 200,
            "body": json.dumps(
                {
                    "message": "Training job created",
                    "training_job_name": job_name,
                    "training_job_arn": response.get("TrainingJobArn", ""),
                    "input_data": input_s3_uri,
                    "output_path": OUTPUT_S3_PREFIX,
                }
            ),
        }
    except sagemaker_client.exceptions.ResourceLimitExceeded as e:
        logger.error(f"SageMaker resource limit exceeded: {e}")
        return {"statusCode": 429, "body": json.dumps({"error": f"Resource limit exceeded: {str(e)}"})}
    except Exception as e:
        logger.error(f"Failed to create training job: {str(e)}")
        return {"statusCode": 500, "body": json.dumps({"error": str(e)})}


def create_ec2_job(event, context):
    if not all([EC2_SUBNET_ID, EC2_SECURITY_GROUP_ID, EC2_IAM_INSTANCE_PROFILE]):
        return {
            "statusCode": 500,
            "body": json.dumps({
                "error": "Missing EC2 config. Set EC2_SUBNET_ID, EC2_SECURITY_GROUP_ID, EC2_IAM_INSTANCE_PROFILE env vars. Run ec2/setup.sh first."
            }),
        }

    bucket, key = parse_s3_event(event)
    logger.info(f"Launching EC2 spot for: s3://{bucket}/{key}")

    timestamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    job_name = f"spamjam-training-{timestamp}"

    try:
        ssm_client = boto3.client("ssm", region_name=AWS_REGION)
        ami_id = ssm_client.get_parameter(
            Name="/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-6.1-x86_64"
        )["Parameter"]["Value"]
    except Exception:
        ami_id = os.environ.get(
            "EC2_AMI_ID",
            "ami-0e53db6fd757e38c7",  # al2023 ap-south-1 fallback
        )

    user_data = base64.b64encode(EC2_USER_DATA.format(
        bucket_name=bucket,
        csv_key=key,
        output_prefix=OUTPUT_S3_PREFIX,
        image_uri=IMAGE_URI,
        aws_region=AWS_REGION,
        job_name=job_name,
        pause_seconds=os.environ.get("PAUSE_SECONDS", "0"),
    ).encode()).decode()

    run_args = {
        "ImageId": ami_id,
        "InstanceType": EC2_INSTANCE_TYPE,
        "SubnetId": EC2_SUBNET_ID,
        "SecurityGroupIds": [EC2_SECURITY_GROUP_ID],
        "IamInstanceProfile": {"Name": EC2_IAM_INSTANCE_PROFILE},
        "UserData": user_data,
        "MinCount": 1,
        "MaxCount": 1,
        "TagSpecifications": [{
            "ResourceType": "instance",
            "Tags": [
                {"Key": "Name", "Value": job_name},
                {"Key": "purpose", "Value": "training"},
            ],
        }],
    }

    # Try Spot first
    spot_args = dict(run_args)
    spot_args["InstanceMarketOptions"] = {
        "MarketType": "spot",
        "SpotOptions": {
            "MaxPrice": SPOT_MAX_PRICE,
            "SpotInstanceType": "one-time",
        },
    }

    launched_mode = None
    try:
        logger.info(f"Attempting Spot launch: {EC2_INSTANCE_TYPE}")
        response = ec2_client.run_instances(**spot_args)
        launched_mode = "spot"
    except ec2_client.exceptions.ClientError as e:
        error_code = e.response["Error"]["Code"]
        error_msg = e.response["Error"]["Message"]
        logger.warning(f"Spot failed: {error_code} - {error_msg}")

        if "InsufficientInstanceCapacity" in error_code or "capacity" in error_msg.lower():
            logger.info("Retrying with On-Demand...")
            try:
                response = ec2_client.run_instances(**run_args)
                launched_mode = "on-demand"
            except Exception as e2:
                logger.error(f"On-Demand launch also failed: {str(e2)}")
                return {"statusCode": 500, "body": json.dumps({"error": str(e2)})}
        else:
            logger.error(f"Failed to launch EC2 instance: {error_msg}")
            return {"statusCode": 500, "body": json.dumps({"error": str(e)})}
    except Exception as e:
        logger.error(f"Failed to launch EC2 instance: {str(e)}")
        return {"statusCode": 500, "body": json.dumps({"error": str(e)})}

    instance_id = response["Instances"][0]["InstanceId"]
    logger.info(f"EC2 {launched_mode} instance launched: {instance_id} ({EC2_INSTANCE_TYPE})")

    return {
        "statusCode": 200,
        "body": json.dumps({
            "message": f"Training started on EC2 {launched_mode} instance",
            "job_name": job_name,
            "instance_id": instance_id,
            "instance_type": EC2_INSTANCE_TYPE,
            "pricing": launched_mode,
            "input_data": f"s3://{bucket}/{key}",
            "output_path": f"{OUTPUT_S3_PREFIX}/{job_name}/output/model/",
        }),
    }


def get_evaluation(event, context):
    job_name = event.get("training_job_name")
    if not job_name:
        return {"statusCode": 400, "body": json.dumps({"error": "Missing training_job_name"})}

    try:
        response = sagemaker_client.describe_training_job(TrainingJobName=job_name)
    except Exception as e:
        logger.error(f"Failed to describe training job: {str(e)}")
        return {"statusCode": 500, "body": json.dumps({"error": str(e)})}

    status = response["TrainingJobStatus"]

    if status == "Completed":
        metrics = response.get("FinalMetricDataList", [])
        eval_results = {m["MetricName"]: m["Value"] for m in metrics}
        return {
            "statusCode": 200,
            "body": json.dumps(
                {
                    "training_job_name": job_name,
                    "status": status,
                    "evaluation_metrics": eval_results,
                    "model_artifacts": response.get("ModelArtifacts", {}).get("S3ModelArtifacts", ""),
                    "output_path": response.get("OutputDataConfig", {}).get("S3OutputPath", ""),
                    "training_time_seconds": response.get("TrainingTimeInSeconds", 0),
                    "billable_seconds": response.get("BillableTimeInSeconds", 0),
                }
            ),
        }
    elif status == "Failed":
        reason = response.get("FailureReason", "Unknown")
        return {
            "statusCode": 200,
            "body": json.dumps({"training_job_name": job_name, "status": "Failed", "reason": reason}),
        }
    elif status == "Stopped":
        return {
            "statusCode": 200,
            "body": json.dumps({"training_job_name": job_name, "status": "Stopped"}),
        }
    else:
        return {
            "statusCode": 200,
            "body": json.dumps({"training_job_name": job_name, "status": status, "message": "Training not yet complete"}),
        }


def lambda_handler(event, context):
    logger.info(f"Received event: {json.dumps(event)}")

    if "Records" in event:
        if TRAINING_BACKEND == "ec2":
            return create_ec2_job(event, context)
        else:
            return create_training_job(event, context)
    elif "training_job_name" in event:
        return get_evaluation(event, context)
    else:
        return {
            "statusCode": 400,
            "body": json.dumps({"error": "Unknown event type. Expected S3 event or training_job_name."}),
        }