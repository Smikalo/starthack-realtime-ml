#!/bin/bash
set -e
PUBLIC_IP="3.77.202.1"
KEY="starthack-key.pem"

echo "=== ⚡ Updating Audio Logic on $PUBLIC_IP ==="

# Upload python files
scp -o StrictHostKeyChecking=no -i "$KEY" \
    audio_processor.py \
    ec2-user@$PUBLIC_IP:/tmp/

# Move files and restart service
ssh -o StrictHostKeyChecking=no -i "$KEY" ec2-user@$PUBLIC_IP << 'EOF'
    sudo mv /tmp/audio_processor.py /app/
    sudo chown ec2-user:ec2-user /app/audio_processor.py
    echo "Restarting service..."
    sudo systemctl restart starthack
EOF

echo "✅ Update Complete."