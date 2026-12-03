#!/bin/bash
# Copy this checkout's patches/, trial/ and tools/ to /opt/heliostat-repo on an Arch host (default heliostat-arch).
# Run from the repo's top folder in Git Bash on the Windows PC: trial/deploy/arch/push.sh [host]
set -euo pipefail
HOST=${1:-heliostat-arch}
SSHCFG=${SSHCFG:-C:/Hyper-V/heliostat-dev/ssh_config}
tar czf - --exclude=__pycache__ --exclude=wlproto patches trial tools |
    ssh -F "$SSHCFG" "$HOST" 'rm -rf /opt/heliostat-repo && mkdir -p /opt/heliostat-repo &&
        tar xzf - --no-same-owner -C /opt/heliostat-repo && chmod +x /opt/heliostat-repo/trial/deploy/arch/*.sh'
