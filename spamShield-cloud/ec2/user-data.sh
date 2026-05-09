#!/usr/bin/env bash
# === SpamJam EC2 Training Bootstrap ===
# Runs at instance boot: pulls ECR image, trains model, uploads model + logs to S3, self-terminates.

BUCKET_NAME="{{BUCKET_NAME}}"
CSV_KEY="{{CSV_KEY}}"
OUTPUT_PREFIX="{{OUTPUT_PREFIX}}"
IMAGE_URI="{{IMAGE_URI}}"
AWS_REGION="{{AWS_REGION}}"
JOB_NAME="{{JOB_NAME}}"
PAUSE_SECONDS="{{PAUSE_SECONDS}}"

LOG_DIR="/tmp/training"
LOG_FILE="$LOG_DIR/training.log"
INSTANCE_ID=""
TRAINING_OK=false

# --- Helper functions ---
get_instance_id() {
    local TOKEN
    TOKEN=$(curl -s -X PUT "http://169.254.169.254/latest/api/token" \
        -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
    INSTANCE_ID=$(curl -s -H "X-aws-ec2-metadata-token: $TOKEN" \
        http://169.254.169.254/latest/meta-data/instance-id)
}

log() {
    local msg="[$(date '+%Y-%m-%d %H:%M:%S')] $*"
    echo "$msg" | tee -a "$LOG_FILE"
}

upload_logs() {
    get_instance_id 2>/dev/null || true
    local log_prefix="${OUTPUT_PREFIX}/${JOB_NAME}/logs"
    local status="failure"
    if [ "$TRAINING_OK" = true ]; then
        status="success"
    fi

    log "Uploading logs to ${log_prefix}/"
    {
        log "Instance ID: ${INSTANCE_ID:-unknown}"
        log "Status: $status"
        log "--- System Info ---"
        free -h
        echo ""
        df -h /
        echo ""
        cat /sys/fs/cgroup/memory/memory.limit_in_bytes 2>/dev/null && echo "" || true
    } >> "$LOG_FILE"

    # Upload log file + system info
    aws s3 cp "$LOG_FILE" "${log_prefix}/training.log" --region "$AWS_REGION" || true

    # Upload docker info
    docker info 2>/dev/null > "$LOG_DIR/docker-info.log" || true
    aws s3 cp "$LOG_DIR/docker-info.log" "${log_prefix}/docker-info.log" --region "$AWS_REGION" || true

    # Upload exit summary
    local summary="${LOG_DIR}/summary.json"
    printf '{"job_name":"%s","instance_id":"%s","status":"%s","timestamp":"%s"}\n' \
        "${JOB_NAME}" "${INSTANCE_ID:-unknown}" "$status" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        > "$summary"
    aws s3 cp "$summary" "${log_prefix}/summary.json" --region "$AWS_REGION" || true
}

cleanup() {
    local exit_code=$?
    log "Cleanup triggered (exit code: $exit_code, training_ok: $TRAINING_OK)"

    if [ "$exit_code" -ne 0 ] || [ "$TRAINING_OK" != true ]; then
        set +e  # don't let upload errors prevent termination
    fi

    upload_logs

    log "Terminating instance..."
    get_instance_id
    aws ec2 terminate-instances --instance-ids "${INSTANCE_ID}" --region "$AWS_REGION" || true
}
trap cleanup EXIT

# --- Main ---
mkdir -p "$LOG_DIR/input" "$LOG_DIR/output" "$LOG_DIR/model"
exec >> "$LOG_FILE" 2>&1

log "=== SpamJam EC2 Training Bootstrap ==="
log "Job:     ${JOB_NAME}"
log "Input:   s3://${BUCKET_NAME}/${CSV_KEY}"
log "Output:  ${OUTPUT_PREFIX}"
log "Region:  ${AWS_REGION}"
log "Image:   ${IMAGE_URI}"

# Start periodic log uploader immediately (syncs every 30s from boot onward)
LOG_PREFIX="${OUTPUT_PREFIX}/${JOB_NAME}/logs"
aws s3 cp "$LOG_FILE" "${LOG_PREFIX}/training.log" --region "$AWS_REGION" 2>&1 || log "WARNING: initial log upload failed"
(
    while true; do
        sleep 30
        aws s3 cp "$LOG_FILE" "${LOG_PREFIX}/training.log" --region "$AWS_REGION" 2>&1 || true
    done
) &
LOG_SYNC_PID=$!
log "Log syncer started (PID=$LOG_SYNC_PID), uploading every 30s"

# Install packages
log "Installing packages..."
yum update -y 2>&1 || log "WARNING: yum update had errors (continuing)"
yum install -y docker awscli jq 2>&1 || log "WARNING: package install had errors"

# Start Docker
log "Starting Docker..."
systemctl start docker 2>/dev/null || dockerd &
sleep 5
docker info 2>&1 | head -5 || log "WARNING: docker info failed"

# Login to ECR
log "Logging in to ECR..."
ECR_HOST=$(echo "$IMAGE_URI" | cut -d'/' -f1)
aws ecr get-login-password --region "$AWS_REGION" 2>/dev/null | \
    docker login --username AWS --password-stdin "$ECR_HOST" 2>&1 || {
    log "ERROR: ECR login failed"
    exit 1
}

# Pull image
log "Pulling training image..."
if ! docker pull "$IMAGE_URI" 2>&1; then
    log "ERROR: Docker pull failed"
    exit 1
fi
log "Image pulled successfully"

# Download all CSVs from feedback/ prefix
log "Downloading all CSVs from S3..."
if ! aws s3 cp "s3://${BUCKET_NAME}/feedback/" "$LOG_DIR/input/" --recursive --exclude "*" --include "*.csv" --region "$AWS_REGION" 2>&1; then
    log "ERROR: S3 download failed"
    exit 1
fi
log "CSVs downloaded: $(ls -la "$LOG_DIR/input/")"

# Run training
if [ -n "${PAUSE_SECONDS}" ] && [ "${PAUSE_SECONDS}" != "0" ]; then
    log "DEBUG: Pausing ${PAUSE_SECONDS}s before training (SSH in now)"
    sleep "${PAUSE_SECONDS}"
fi
log "=== Starting training ==="
echo ""

if docker run --rm \
    -v "$LOG_DIR/input:/opt/ml/input/data/train" \
    -v "$LOG_DIR/output:/opt/ml/output" \
    -v "$LOG_DIR/model:/opt/ml/model" \
    "$IMAGE_URI" 2>&1; then
    kill "$LOG_SYNC_PID" 2>/dev/null || true
    log "=== Training complete ==="
    TRAINING_OK=true
else
    kill "$LOG_SYNC_PID" 2>/dev/null || true
    log "ERROR: Training failed inside Docker container"
    exit 1
fi

# Upload model
log "Uploading model to S3..."
if [ "$(ls -A "$LOG_DIR/model" 2>/dev/null)" ]; then
    aws s3 cp "$LOG_DIR/model/" "${OUTPUT_PREFIX}/${JOB_NAME}/output/model/" --recursive --region "$AWS_REGION" 2>&1 || {
        log "ERROR: Model upload failed"
        exit 1
    }
    log "Model uploaded successfully"
else
    log "WARNING: Model directory is empty, nothing to upload"
fi

# Upload eval stats separately for easy retrieval
if [ -f "$LOG_DIR/model/eval_stats.json" ]; then
    aws s3 cp "$LOG_DIR/model/eval_stats.json" \
        "${OUTPUT_PREFIX}/${JOB_NAME}/output/model/eval_stats.json" --region "$AWS_REGION" 2>&1 || true
    log "Eval stats uploaded"
fi

log "=== Pipeline complete ==="