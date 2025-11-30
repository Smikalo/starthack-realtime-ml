#!/bin/bash
set -e
PUBLIC_IP="3.77.202.1"
KEY_NAME="starthack-key"

echo "=== ⚡ Updating Configuration on $PUBLIC_IP ==="

# 1. Prepare Environment File Locally
cat > .env.prod <<EOF
DB_URL=postgresql://neondb_owner:npg_zAtKs8D3WvHd@ep-damp-butterfly-ag05yses-pooler.c-2.eu-central-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require
AWS_REGION=eu-west-1
PORT=5147
FRONTEND_ORIGINS=*
EOF

# 2. Upload Files
scp -o StrictHostKeyChecking=no -i "${KEY_NAME}.pem" \
    audio_processor.py main.py .env.prod \
    ec2-user@$PUBLIC_IP:/tmp/

# 3. Apply Update
ssh -o StrictHostKeyChecking=no -i "${KEY_NAME}.pem" ec2-user@$PUBLIC_IP << 'EOF'
    sudo mv /tmp/audio_processor.py /app/
    sudo mv /tmp/main.py /app/
    sudo mv /tmp/.env.prod /app/.env
    sudo chown ec2-user:ec2-user /app/*

    echo "Restarting Service..."
    sudo systemctl restart starthack --no-block
EOF

echo "✅ Update Sent."
echo "Checking logs in 5 seconds..."
sleep 5
ssh -i "${KEY_NAME}.pem" ec2-user@$PUBLIC_IP "sudo journalctl -u starthack -n 20 --no-pager"