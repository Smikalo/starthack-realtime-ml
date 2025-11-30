#!/bin/bash
set -e

# Disable AWS CLI pager
export AWS_PAGER=""

# Configuration
APP_NAME="starthack-backend"
REGION="eu-central-1"
INSTANCE_TYPE="t3.small"
AMI_ID=$(aws ec2 describe-images --region $REGION --owners amazon --filters "Name=name,Values=al2023-ami-2023.*-x86_64" "Name=state,Values=available" --query "sort_by(Images, &CreationDate)[-1].ImageId" --output text)

KEY_NAME="starthack-key"
SEC_GROUP_NAME="starthack-sg"
IAM_ROLE_NAME="StarthackBackendRole"
IAM_PROFILE_NAME="StarthackBackendProfile"

echo "=== 🚀 Starting AWS Deployment for $APP_NAME ==="
echo "    Region: $REGION"
echo "    AMI: $AMI_ID"

# 1. Network Setup
echo "--> Detecting Network Config..."
VPC_ID=$(aws ec2 describe-vpcs --filters "Name=isDefault,Values=true" --query "Vpcs[0].VpcId" --output text)
if [ "$VPC_ID" == "None" ] || [ -z "$VPC_ID" ]; then
    echo "    No default VPC found. Using first available VPC..."
    VPC_ID=$(aws ec2 describe-vpcs --query "Vpcs[0].VpcId" --output text)
fi
# Pick a random subnet
SUBNET_ID=$(aws ec2 describe-subnets --filters "Name=vpc-id,Values=$VPC_ID" --query "Subnets[0].SubnetId" --output text)
echo "    Using VPC: $VPC_ID | Subnet: $SUBNET_ID"

# 2. Security Group (THE FIX: ENFORCE RULES)
echo "--> Configuring Security Group..."
SG_ID=$(aws ec2 describe-security-groups --filters "Name=group-name,Values=$SEC_GROUP_NAME" --query "SecurityGroups[0].GroupId" --output text 2>/dev/null || true)

if [ "$SG_ID" == "None" ] || [ -z "$SG_ID" ]; then
    echo "    Creating new Security Group..."
    SG_ID=$(aws ec2 create-security-group --group-name $SEC_GROUP_NAME --description "Security group for Starthack Backend" --vpc-id $VPC_ID --output text)
else
    echo "    Found existing Security Group: $SG_ID"
fi

echo "    Enforcing Firewall Rules (SSH:22, App:5147)..."
# We use || true to suppress errors if the rule already exists
aws ec2 authorize-security-group-ingress --group-id $SG_ID --protocol tcp --port 22 --cidr 0.0.0.0/0 >/dev/null 2>&1 || true
aws ec2 authorize-security-group-ingress --group-id $SG_ID --protocol tcp --port 5147 --cidr 0.0.0.0/0 >/dev/null 2>&1 || true


# 3. Key Pair
echo "--> Checking Key Pair..."
if ! aws ec2 describe-key-pairs --key-names $KEY_NAME >/dev/null 2>&1; then
    echo "    Creating Key Pair..."
    aws ec2 create-key-pair --key-name $KEY_NAME --query 'KeyMaterial' --output text > "${KEY_NAME}.pem"
    chmod 400 "${KEY_NAME}.pem"
else
    echo "    Using existing Key Pair"
    # Ensure we actually have the file, otherwise SSH fails later
    if [ ! -f "${KEY_NAME}.pem" ]; then
        echo "⚠️  WARNING: ${KEY_NAME}.pem not found locally. Re-creating..."
        aws ec2 delete-key-pair --key-name $KEY_NAME
        aws ec2 create-key-pair --key-name $KEY_NAME --query 'KeyMaterial' --output text > "${KEY_NAME}.pem"
        chmod 400 "${KEY_NAME}.pem"
    fi
fi

# 4. IAM Role
echo "--> Configuring IAM Role..."
if ! aws iam get-role --role-name $IAM_ROLE_NAME >/dev/null 2>&1; then
    echo "    Creating IAM Role..."
    cat > trust-policy.json <<EOF
{
  "Version": "2012-10-17",
  "Statement": [{"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"}, "Action": "sts:AssumeRole"}]
}
EOF
    aws iam create-role --role-name $IAM_ROLE_NAME --assume-role-policy-document file://trust-policy.json >/dev/null

    cat > permission-policy.json <<EOF
{
    "Version": "2012-10-17",
    "Statement": [{"Effect": "Allow", "Action": ["transcribe:*", "bedrock:*"], "Resource": "*"}]
}
EOF
    aws iam put-role-policy --role-name $IAM_ROLE_NAME --policy-name StarthackPermissions --policy-document file://permission-policy.json
    aws iam create-instance-profile --instance-profile-name $IAM_PROFILE_NAME >/dev/null 2>&1 || true
    aws iam add-role-to-instance-profile --instance-profile-name $IAM_PROFILE_NAME --role-name $IAM_ROLE_NAME >/dev/null 2>&1 || true
    rm trust-policy.json permission-policy.json
    sleep 5
else
    echo "    Using existing IAM Role"
fi

# 5. Launch Instance
echo "--> Launching EC2 Instance..."
EXISTING_INSTANCE=$(aws ec2 describe-instances --filters "Name=tag:Name,Values=$APP_NAME" "Name=instance-state-name,Values=running" --query "Reservations[0].Instances[0].InstanceId" --output text)

if [ "$EXISTING_INSTANCE" != "None" ] && [ ! -z "$EXISTING_INSTANCE" ]; then
    INSTANCE_ID=$EXISTING_INSTANCE
    echo "    Found running instance: $INSTANCE_ID"
else
    INSTANCE_ID=$(aws ec2 run-instances \
        --image-id $AMI_ID \
        --count 1 \
        --instance-type $INSTANCE_TYPE \
        --key-name $KEY_NAME \
        --security-group-ids $SG_ID \
        --subnet-id $SUBNET_ID \
        --associate-public-ip-address \
        --iam-instance-profile Name=$IAM_PROFILE_NAME \
        --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$APP_NAME}]" \
        --query 'Instances[0].InstanceId' \
        --output text)
    echo "    Launched new instance: $INSTANCE_ID"
fi

# 6. Fetch Public IP
echo "--> Monitoring Instance..."
attempt=0
while [ $attempt -lt 40 ]; do
    INSTANCE_INFO=$(aws ec2 describe-instances --instance-ids $INSTANCE_ID --query 'Reservations[0].Instances[0].[State.Name, PublicIpAddress, StateTransitionReason]' --output text)
    read STATE PUBLIC_IP REASON <<< "$INSTANCE_INFO"

    if [ "$STATE" == "terminated" ] || [ "$STATE" == "shutting-down" ]; then
        echo "❌ Instance terminated: $REASON"
        exit 1
    fi

    if [ "$PUBLIC_IP" != "None" ] && [ ! -z "$PUBLIC_IP" ]; then
        echo "    ✅ Instance is ONLINE. IP: $PUBLIC_IP"
        break
    fi
    echo "    [$attempt/40] Status: $STATE | Waiting for IP..."
    sleep 3
    attempt=$((attempt+1))
done

if [ "$PUBLIC_IP" == "None" ]; then
    echo "❌ TIMEOUT: No IP assigned."
    aws ec2 terminate-instances --instance-ids $INSTANCE_ID
    exit 1
fi

# 7. Wait for SSH
echo "--> Waiting for SSH to open port 22..."
count=0
while [ $count -lt 30 ]; do
    if nc -z -w 1 $PUBLIC_IP 22 2>/dev/null; then
        echo "    SSH is up!"
        break
    fi
    printf "."
    sleep 5
    count=$((count+1))
done

# If SSH still fails after loop
if ! nc -z -w 1 $PUBLIC_IP 22 2>/dev/null; then
    echo ""
    echo "❌ SSH Timed out."
    echo "   Troubleshooting:"
    echo "   1. Check if Subnet $SUBNET_ID has an Internet Gateway attached in AWS Console."
    echo "   2. Security Group $SG_ID should have Inbound Rule: Port 22 0.0.0.0/0."
    exit 1
fi

sleep 5

# 8. Deploy Code
echo "--> Deploying..."

cat > server_setup.sh <<EOF
#!/bin/bash
set -e
echo "--> Installing System Dependencies..."
sudo dnf update -y
# Install git and compilers
sudo dnf install -y python3-pip python3-devel gcc portaudio-devel git nc

echo "--> Setup App Directory..."
sudo mkdir -p /app
sudo chown ec2-user:ec2-user /app

cd /app
if [ ! -d "venv" ]; then
    python3 -m venv venv
fi
source venv/bin/activate
pip install --upgrade pip

echo "--> Installing Python Libraries..."
pip install --force-reinstall --no-cache-dir amazon-transcribe==0.6.4 awscrt boto3
pip install -r requirements.txt

echo "--> creating service..."
cat <<SERVICE | sudo tee /etc/systemd/system/starthack.service
[Unit]
Description=Starthack Backend
After=network.target

[Service]
User=ec2-user
WorkingDirectory=/app
ExecStart=/app/venv/bin/python -m uvicorn main:app --host 0.0.0.0 --port 5147
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
SERVICE

sudo systemctl daemon-reload
sudo systemctl enable starthack
sudo systemctl restart starthack
echo "--> Service Started!"
EOF

scp -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -i "${KEY_NAME}.pem" \
    requirements.txt main.py agents.py router.py email_client.py audio_processor.py .env \
    ec2-user@$PUBLIC_IP:/tmp/

ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -i "${KEY_NAME}.pem" ec2-user@$PUBLIC_IP << 'ENDSSH'
    sudo mkdir -p /app
    sudo chown ec2-user:ec2-user /app
    mv /tmp/requirements.txt /tmp/*.py /tmp/.env /app/
    bash -s
ENDSSH
< server_setup.sh
rm server_setup.sh

echo ""
echo "=========================================================="
echo "🎉 DEPLOYMENT COMPLETE!"
echo "Server IP: $PUBLIC_IP"
echo "WebSocket URL: ws://$PUBLIC_IP:5147/ws/transcribe"
echo "=========================================================="