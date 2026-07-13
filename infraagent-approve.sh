#!/bin/bash
# InfraAgent interactive approval tool
# Run this after a wall broadcast notification to review and approve/reject
# a pending high-risk action (currently: FM-03 network unreachability).
#
# Install as a short command so operators can find it easily:
#   sudo ln -sf ~/infraagent/infraagent-approve.sh /usr/local/bin/agent-check

PENDING_FILE="$HOME/infraagent/logs/pending_approval.txt"

if [ ! -f "$PENDING_FILE" ]; then
    echo "No pending approval at this time."
    exit 0
fi

echo "=================================="
echo " INFRAAGENT — PENDING APPROVAL"
echo "=================================="
cat "$PENDING_FILE"
echo "=================================="
echo ""
read -p "Approve this action? [Y/N]: " response

case "$response" in
    [Yy]* )
        echo "Approving..."
        curl -s -X POST http://localhost:8000/approve | python3 -m json.tool
        ;;
    [Nn]* )
        echo "Rejecting..."
        curl -s -X POST http://localhost:8000/reject | python3 -m json.tool
        ;;
    * )
        echo "Invalid response. No action taken. Run this script again to respond."
        exit 1
        ;;
esac
