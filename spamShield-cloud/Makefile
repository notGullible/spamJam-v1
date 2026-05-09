.PHONY: deploy setup update-lambda train status logs-lambda logs-training model eval clean
.PHONY: debug-on debug-off debug-ssh debug-instance debug-logs-s3 debug-show
.PHONY: help

AWS_REGION ?= ap-south-1
BUCKET_NAME ?= my-new-training-data
LAMBDA_NAME ?= spamjam-training-trigger

# ─────────────────────────────────────────────────────────────
#  NORMAL OPERATIONS
# ─────────────────────────────────────────────────────────────

help:
	@echo "=== Normal Commands ==="
	@echo "  make deploy-image     Build & push Docker image to ECR"
	@echo "  make setup-infra      Create all AWS infrastructure"
	@echo "  make update-lambda    Redeploy Lambda code only"
	@echo "  make train            Upload CSV to S3 → trigger training"
	@echo "  make status           Show running training instances"
	@echo "  make logs-lambda      Tail Lambda CloudWatch logs"
	@echo "  make logs-training    Fetch latest training log from S3"
	@echo "  make model            List model outputs in S3"
	@echo "  make eval JOB=<name>  Get eval stats for a training job"
	@echo "  make clean            Terminate leftover training instances"
	@echo ""
	@echo "=== Debug Commands ==="
	@echo "  make debug-on         Enable debug mode (pauses before training)"
	@echo "  make debug-off        Disable debug mode (resume auto-training)"
	@echo "  make debug-instance   Show running training instance ID"
	@echo "  make debug-ssh        SSH into running training instance"
	@echo "  make debug-logs-s3    List all log files in S3"
	@echo "  make debug-show       Show full debug section help"

deploy-image:
	./deploy-slim.sh

setup-infra:
	./infra.sh

update-lambda:
	./update-lambda.sh

train:
	@if [ -z "$(CSV)" ]; then \
		echo "Usage: make train CSV=<path/to/file.csv>"; \
		exit 1; \
	fi
	aws s3 cp $(CSV) "s3://$(BUCKET_NAME)/feedback/$$(date -u +%Y-%m-%dT%H-%M-%S)Z_data.csv" --region $(AWS_REGION)
	@echo ""
	@echo "Training triggered! Check progress:"
	@echo "  make logs-lambda"
	@echo "  make logs-training (after 90s)"

status:
	@echo "=== Running Training Instances ==="
	aws ec2 describe-instances \
		--filters Name=instance-state-name,Values=running,pending \
		          Name=tag:purpose,Values=training \
		--region $(AWS_REGION) \
		--query 'Reservations[*].Instances[*].[InstanceId,InstanceType,LaunchTime,Tags[?Key==`Name`].Value|[0],State.Name]' \
		--output table

logs-lambda:
	aws logs tail /aws/lambda/$(LAMBDA_NAME) --region $(AWS_REGION) --since 5m --follow

logs-training:
	@LATEST=$$(aws s3 ls "s3://$(BUCKET_NAME)/models/" --region $(AWS_REGION) | sort | tail -1 | awk '{print $$2}'); \
	if [ -z "$$LATEST" ]; then \
		echo "No training jobs found in S3"; \
		exit 1; \
	fi; \
	echo "=== Latest job: $$LATEST ==="; \
	echo "Summary:"; \
	aws s3 cp "s3://$(BUCKET_NAME)/models/$${LATEST}logs/summary.json" - --region $(AWS_REGION) 2>/dev/null || echo "  (logs not ready yet, wait 90s after trigger)"; \
	echo ""; \
	echo "Full log:"; \
	aws s3 cp "s3://$(BUCKET_NAME)/models/$${LATEST}logs/training.log" - --region $(AWS_REGION) 2>/dev/null || echo "  (not ready yet)"

model:
	@echo "=== Model Outputs ==="
	@aws s3 ls "s3://$(BUCKET_NAME)/models/" --region $(AWS_REGION)

eval:
	@if [ -z "$(JOB)" ]; then \
		echo "Usage: make eval JOB=<job-name>"; \
		echo "Example: make eval JOB=spamjam-training-20260427-065128"; \
		exit 1; \
	fi
	aws lambda invoke \
		--function-name $(LAMBDA_NAME) \
		--region $(AWS_REGION) \
		--payload '{"training_job_name":"$(JOB)"}' \
		--cli-binary-format raw-in-base64-out \
		/dev/stdout | python3 -m json.tool

clean:
	@INSTANCES=$$(aws ec2 describe-instances \
		--filters Name=instance-state-name,Values=running,pending,stopped \
		          Name=tag:purpose,Values=training \
		--region $(AWS_REGION) \
		--query 'Reservations[*].Instances[*].InstanceId' \
		--output text); \
	if [ -z "$$INSTANCES" ]; then \
		echo "No training instances to clean up"; \
	else \
		echo "Terminating: $$INSTANCES"; \
		aws ec2 terminate-instances --instance-ids $$INSTANCES --region $(AWS_REGION); \
	fi

# ─────────────────────────────────────────────────────────────
#  DEBUG OPERATIONS
# ─────────────────────────────────────────────────────────────

debug-on:
	@echo "Enabling debug mode (300s pause before training)..."
	@aws lambda update-function-configuration \
		--function-name $(LAMBDA_NAME) \
		--region $(AWS_REGION) \
		--environment '{"Variables":{"IMAGE_URI":"510664426299.dkr.ecr.ap-south-1.amazonaws.com/spamjam-training-slim:latest","SAGEMAKER_ROLE_ARN":"arn:aws:iam::510664426299:role/SageMakerExecutionRole","OUTPUT_S3_PREFIX":"s3://my-new-training-data/models","TRAINING_BACKEND":"ec2","DEPLOY_REGION":"ap-south-1","EC2_INSTANCE_TYPE":"c7i-flex.large","EC2_SUBNET_ID":"subnet-03fe3598810aa1ef8","EC2_SECURITY_GROUP_ID":"sg-09595b6f44c342b55","EC2_IAM_INSTANCE_PROFILE":"EC2TrainingProfile","SPOT_MAX_PRICE":"0.05","INSTANCE_TYPE":"ml.m5.large","PAUSE_SECONDS":"300"}}'
	@echo "Debug enabled. Upload CSV, then use:"
	@echo "  make debug-instance    (wait ~90s for boot)"
	@echo "  make debug-ssh"

debug-off:
	@echo "Disabling debug mode..."
	@aws lambda update-function-configuration \
		--function-name $(LAMBDA_NAME) \
		--region $(AWS_REGION) \
		--environment '{"Variables":{"IMAGE_URI":"510664426299.dkr.ecr.ap-south-1.amazonaws.com/spamjam-training-slim:latest","SAGEMAKER_ROLE_ARN":"arn:aws:iam::510664426299:role/SageMakerExecutionRole","OUTPUT_S3_PREFIX":"s3://my-new-training-data/models","TRAINING_BACKEND":"ec2","DEPLOY_REGION":"ap-south-1","EC2_INSTANCE_TYPE":"c7i-flex.large","EC2_SUBNET_ID":"subnet-03fe3598810aa1ef8","EC2_SECURITY_GROUP_ID":"sg-09595b6f44c342b55","EC2_IAM_INSTANCE_PROFILE":"EC2TrainingProfile","SPOT_MAX_PRICE":"0.05","INSTANCE_TYPE":"ml.m5.large"}}'
	@echo "Debug mode disabled. Training will run automatically."

debug-instance:
	@echo "Running training instances..."
	@aws ec2 describe-instances \
		--filters Name=instance-state-name,Values=running \
		          Name=tag:purpose,Values=training \
		--region $(AWS_REGION) \
		--query 'Reservations[*].Instances[*].[InstanceId,InstanceType,LaunchTime,PublicIpAddress,State.Name]' \
		--output table

debug-ssh:
	@INSTANCE_ID=$$(aws ec2 describe-instances \
		--filters Name=instance-state-name,Values=running \
		          Name=tag:purpose,Values=training \
		--region $(AWS_REGION) \
		--query 'Reservations[0].Instances[0].InstanceId' \
		--output text 2>/dev/null); \
	if [ -z "$$INSTANCE_ID" ] || [ "$$INSTANCE_ID" = "None" ]; then \
		echo "No running training instance found."; \
		echo "Run: make debug-on && make train CSV=data.csv (then wait 90s)"; \
		exit 1; \
	fi; \
	echo "Instance: $$INSTANCE_ID"; \
	echo "Connecting via EC2 Instance Connect..."; \
	PUBLIC_IP=$$(aws ec2 describe-instances \
		--instance-ids $$INSTANCE_ID \
		--region $(AWS_REGION) \
		--query 'Reservations[0].Instances[0].PublicIpAddress' \
		--output text); \
	aws ec2-instance-connect ssh \
		--instance-id "$$INSTANCE_ID" \
		--region $(AWS_REGION) 2>/dev/null || { \
		echo ""; \
		echo "SSH via CLI failed. Use browser:"; \
		echo "  https://$(AWS_REGION).console.aws.amazon.com/ec2/home?region=$(AWS_REGION)#ConnectToInstance:instanceId=$$INSTANCE_ID"; \
	}

debug-logs-s3:
	@echo "=== S3 Log Files ==="
	@aws s3 ls "s3://$(BUCKET_NAME)/models/" --region $(AWS_REGION) --recursive | grep /logs/

debug-show:
	@echo "=== Debug Mode Walkthrough ==="
	@echo ""
	@echo " Step 1: Enable debug mode"
	@echo "   make debug-on"
	@echo ""
	@echo " Step 2: Upload CSV to trigger"
	@echo "   make train CSV=/path/to/data.csv"
	@echo ""
	@echo " Step 3: Wait for instance to boot (~90s)"
	@echo "   make debug-instance"
	@echo ""
	@echo " Step 4: SSH into the instance"
	@echo "   make debug-ssh"
	@echo ""
	@echo " Step 5: Once inside, watch logs or run training manually:"
	@echo "   tail -f /tmp/training/training.log"
	@echo "   docker run ..."
	@echo ""
	@echo " Step 6: When done debugging, disable debug mode:"
	@echo "   make debug-off"
	@echo ""
	@echo " Step 7: Clean up any leftover instances:"
	@echo "   make clean"